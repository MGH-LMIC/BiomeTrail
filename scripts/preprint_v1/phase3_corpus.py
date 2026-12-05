"""Read-only verification and local FTS5 retrieval for the frozen July v23 corpus.

An original JSONL with external body paths needs independent receipts for its
bytes and the body snapshot. An independently authenticated, self-contained
JSONL export can carry each body in a `full_text` field and use one digest for
both. The hash of a newly discovered candidate only identifies that candidate.

The separate rehydrated mode binds current authenticated PubMed metadata to the
pinned PMID sequence and the verified extraction-era body mapping and hashes.
Its FTS5 external-content view reads citation text from the original body files.

Run `python -m scripts.preprint_v1.phase3_corpus check` for the historical preflight
or use `build-rehydrated` for the authenticated reconstruction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
from bisect import bisect_left
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from scripts.preprint_v1.canonical import HARVEST, PINS, ROOT
from src.sentence_segmenter import segment_sentence_spans

_PMID = re.compile(r"[1-9][0-9]*")
_PMCID = re.compile(r"PMC[1-9][0-9]*")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_START_MARK, _END_MARK = "\x01", "\x02"
_SCHEMA_VERSION = 1
_FILE_SCHEMA_VERSION = 2
_JULY_SCOPE = "july-v23"
REHYDRATED_SCOPE = "rehydrated-pinned-july-v23"
JULY_BODY_MAPPING_SHA256 = "56f3c9362c872a77533b310109e8674cdc8311f037d55b6a6025a38dba257a77"
JULY_EXTRACTION_BODY_SHA256 = "2c920d5688f8ec3e2ffb676a8efd47396512be560ef3c4939b7a127d23e7b96a"
_TOKENIZER = "unicode61 remove_diacritics 0"
_ZERO_SCOPE = (
    "A zero records no shared PMID for these alias sets under FTS5 token-phrase matching "
    "within the verified snapshot's available titles, abstracts, and bodies."
)


@dataclass(frozen=True)
class CorpusPaths:
    pmid_sidecar: Path
    corpus_index: Path
    body_root: Path | None


@dataclass(frozen=True)
class CorpusPins:
    scope: str
    documents: int
    abstracts: int
    full_texts: int
    pmid_sidecar_sha256: str
    corpus_index_sha256: str | None = None
    body_cache_sha256: str | None = None


JULY_PATHS = CorpusPaths(
    ROOT / HARVEST.with_suffix(".pmids.txt"),
    ROOT / "artifacts/papers_v23_union_fulltext.jsonl",
    ROOT / "artifacts/full_text/text_tablefree",
)
JULY_PINS = CorpusPins(
    scope=_JULY_SCOPE,
    documents=241_436,
    abstracts=235_006,
    full_texts=91_647,
    pmid_sidecar_sha256=PINS[HARVEST.with_suffix(".pmids.txt")],
)
MAPPING_PATHS = (
    ROOT / "artifacts/pmid_pmc_crosswalk.json",
    ROOT / "artifacts/manifests/pmid_pmcid_idconv_cache.json",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_counts(pins: CorpusPins) -> dict[str, int]:
    return {"documents": pins.documents, "abstracts": pins.abstracts, "full_texts": pins.full_texts}


def _source_paths(paths: CorpusPaths) -> dict[str, str | None]:
    return {label: str(path) if path is not None else None for label, path in vars(paths).items()}


def _missing_prerequisites(paths: CorpusPaths, pins: CorpusPins) -> list[dict[str, str]]:
    blockers = []
    inputs = [("pmid_sidecar", paths.pmid_sidecar.is_file()), ("corpus_index", paths.corpus_index.is_file())]
    if paths.body_root is not None:
        inputs.append(("body_root", paths.body_root.is_dir()))
    for label, exists in inputs:
        if not exists:
            blockers.append({"input": label, "reason": f"Missing source path: {getattr(paths, label)}"})

    digests = ["pmid_sidecar_sha256", "corpus_index_sha256"]
    if paths.body_root is not None or pins.body_cache_sha256 is not None:
        digests.append("body_cache_sha256")
    for label in digests:
        if not _SHA256.fullmatch(getattr(pins, label) or ""):
            blockers.append({"input": label, "reason": "An independently recorded SHA-256 is required"})

    if pins.scope == _JULY_SCOPE and (
        _expected_counts(pins) != _expected_counts(JULY_PINS)
        or pins.pmid_sidecar_sha256 != JULY_PINS.pmid_sidecar_sha256
    ):
        blockers.append({
            "input": _JULY_SCOPE, "reason": "July v23 coverage and PMID sidecar pin must match the receipts",
        })
    if not (
        pins.scope and pins.documents > 0
        and 0 <= pins.abstracts <= pins.documents
        and 0 <= pins.full_texts <= pins.documents
    ):
        blockers.append({"input": "coverage", "reason": "Invalid expected corpus counts or scope"})
    return blockers


def _read_pmids(path: Path, pins: CorpusPins) -> tuple[str, ...]:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != pins.pmid_sidecar_sha256:
        raise ValueError("PMID sidecar SHA-256 mismatch")
    pmids = tuple(data.decode("ascii").splitlines())
    if len(pmids) != pins.documents or len(set(pmids)) != len(pmids) or any(
        not _PMID.fullmatch(pmid) for pmid in pmids
    ):
        raise ValueError("Pinned PMID sidecar does not contain the expected count of unique canonical PMIDs")
    return pmids


def _text(value: object, *, field: str, pmid: str) -> str:
    if not isinstance(value, str) or any(mark in value for mark in ("\x00", _START_MARK, _END_MARK)):
        raise ValueError(f"Invalid {field} text for PMID {pmid}")
    return value


def _body(record: dict, pmid: str, root: Path | None) -> tuple[str, bytes, str]:
    declared = record.get("full_text_path")
    if declared is not None and not isinstance(declared, str):
        raise ValueError(f"Invalid full_text_path for PMID {pmid}")
    basename = ""
    if declared and declared.strip().lower() != "none":
        pmcid = record.get("pmcid")
        basename = Path(declared).name
        if not isinstance(pmcid, str) or not _PMCID.fullmatch(pmcid) or basename != f"{pmcid}.txt":
            raise ValueError(f"Full-text basename does not match PMCID for PMID {pmid}")

    if root is None:
        if "full_text" not in record:
            raise ValueError(f"Embedded corpus record has no full_text field for PMID {pmid}")
        inline = record["full_text"]
        body = "" if inline is None else _text(inline, field="full_text", pmid=pmid)
        data = body.encode("utf-8")
    elif basename:
        try:
            data = (root / basename).read_bytes()
        except OSError as error:
            raise ValueError(f"Unavailable declared full text for PMID {pmid}: {root / basename}") from error
        body = _text(data.decode("utf-8"), field="body", pmid=pmid)
    else:
        return "", b"", ""

    if (basename or body) and not body.strip():
        raise ValueError(f"Empty full text for PMID {pmid}")
    return body, data, basename


def _snapshot_digest(coverage: dict) -> str:
    parts = (
        coverage["scope"], coverage["pmid_sidecar_sha256"], coverage["corpus_index_sha256"],
        coverage["body_cache_sha256"], coverage["identity_mode"],
    )
    if coverage["identity_mode"] == "file_backed":
        parts += tuple(str(coverage[key]) for key in (
            "body_mapping_sha256", "metadata_receipt_sha256", "rehydration_date",
            "documents", "abstracts", "full_texts", "returned_pmids", "not_returned_pmids", "deleted_pmids",
        ))
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _scan(
    paths: CorpusPaths,
    pins: CorpusPins,
    pmids: tuple[str, ...],
    consume: Callable[[tuple], object] | None = None,
) -> dict:
    """Validate and optionally consume records in the historical harvest order.

    Cache identity is SHA-256 over one ASCII `pmid\tfilename\tsha256(body_bytes)\n`
    line per declared body, in harvest order. Extra cache files remain outside
    the corpus. An inline snapshot uses `-` when it has no historic filename.
    """
    index_sha = hashlib.sha256()
    body_sha = hashlib.sha256()
    present_abstracts = present_bodies = header_bytes = body_bytes = 0
    seen = set()
    with paths.corpus_index.open("rb") as source:
        for row_id, raw in enumerate(source, start=1):
            index_sha.update(raw)
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError(f"Non-object corpus record on line {row_id}")
            pmid = record.get("pmid")
            if not isinstance(pmid, str) or not _PMID.fullmatch(pmid):
                raise ValueError(f"Invalid PMID on line {row_id}")
            if pmid in seen:
                raise ValueError(f"Corpus has duplicate PMID {pmid} on line {row_id}")
            if row_id > len(pmids) or pmid != pmids[row_id - 1]:
                raise ValueError(f"Corpus PMID order differs from the sidecar on line {row_id}")
            seen.add(pmid)

            title = _text(record.get("title"), field="title", pmid=pmid)
            abstract = _text(record.get("abstract"), field="abstract", pmid=pmid)
            body, body_data, basename = _body(record, pmid, paths.body_root)
            has_abstract, has_body = bool(abstract.strip()), bool(body)
            present_abstracts += has_abstract
            present_bodies += has_body
            header_bytes += len(title.encode("utf-8")) + len(abstract.encode("utf-8"))
            if has_body:
                body_bytes += len(body_data)
                digest = hashlib.sha256(body_data).hexdigest()
                body_sha.update(f"{pmid}\t{basename or '-'}\t{digest}\n".encode("ascii"))
            if consume is not None:
                consume((row_id, pmid, title, abstract, body, has_abstract, has_body))

    counts = {"documents": len(seen), "abstracts": present_abstracts, "full_texts": present_bodies}
    if counts != _expected_counts(pins):
        raise ValueError(f"Corpus counts differ from expected: observed {counts}, expected {_expected_counts(pins)}")
    index_digest, body_digest = index_sha.hexdigest(), body_sha.hexdigest()
    if index_digest != pins.corpus_index_sha256:
        raise ValueError("Corpus index SHA-256 mismatch")
    if pins.body_cache_sha256 is not None and body_digest != pins.body_cache_sha256:
        raise ValueError("Body cache SHA-256 mismatch")

    coverage = {
        "scope": pins.scope,
        **counts,
        "exact_verified": True,
        "identity_mode": "embedded" if paths.body_root is None else "separate_cache",
        "pmid_sidecar_sha256": pins.pmid_sidecar_sha256,
        "corpus_index_sha256": index_digest,
        "body_cache_sha256": body_digest,
        "title_abstract_bytes": header_bytes,
        "full_text_bytes": body_bytes,
    }
    return {**coverage, "snapshot_sha256": _snapshot_digest(coverage)}


def check_corpus(paths: CorpusPaths = JULY_PATHS, pins: CorpusPins = JULY_PINS) -> dict:
    """Return exact coverage when all materials verify, or explain the unresolved inputs."""
    blockers = _missing_prerequisites(paths, pins)
    sidecar = None
    pmids = ()
    if paths.pmid_sidecar.is_file():
        try:
            pmids = _read_pmids(paths.pmid_sidecar, pins)
            sidecar = {"documents": len(pmids), "sha256": pins.pmid_sidecar_sha256}
        except (OSError, ValueError) as error:
            blockers.append({"input": "pmid_sidecar", "reason": str(error)})

    coverage = {"scope": pins.scope, "exact_verified": False, **dict.fromkeys(_expected_counts(pins))}
    if not blockers:
        try:
            coverage = _scan(paths, pins, pmids)
        except (OSError, ValueError) as error:
            blockers.append({"input": "corpus_material", "reason": str(error)})
    return {
        "status": "blocked" if blockers else "verified",
        "coverage": coverage,
        "expected_counts": _expected_counts(pins),
        "pmid_sidecar": sidecar,
        "paths": _source_paths(paths),
        "blockers": blockers,
    }


_SCHEMA = f"""
    CREATE TABLE documents (
        id INTEGER PRIMARY KEY,
        pmid TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        abstract TEXT NOT NULL,
        body TEXT NOT NULL,
        has_abstract INTEGER NOT NULL CHECK (has_abstract IN (0, 1)),
        has_body INTEGER NOT NULL CHECK (has_body IN (0, 1))
    );
    CREATE VIEW abstract_documents AS
        SELECT id, title, abstract FROM documents WHERE has_abstract = 1;
    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE VIRTUAL TABLE full_fts USING fts5(
        title, abstract, body, content='documents', content_rowid='id', tokenize='{_TOKENIZER}'
    );
    CREATE VIRTUAL TABLE abstract_fts USING fts5(
        title, abstract, content='abstract_documents', content_rowid='id', tokenize='{_TOKENIZER}'
    );
"""


def build_index(output: Path, paths: CorpusPaths = JULY_PATHS, pins: CorpusPins = JULY_PINS) -> dict:
    """Build both searchable evidence windows, then atomically publish the verified database."""
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    blockers = _missing_prerequisites(paths, pins)
    if blockers:
        raise ValueError("; ".join(f"{item['input']}: {item['reason']}" for item in blockers))
    pmids = _read_pmids(paths.pmid_sidecar, pins)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}.", dir=output.parent) as work:
        staged = Path(work) / "index.sqlite"
        with closing(sqlite3.connect(staged)) as db:
            # The private staging file is disposable even if interrupted.
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-65536")
            db.executescript(_SCHEMA)
            with db:
                coverage = _scan(
                    paths, pins, pmids,
                    lambda row: db.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?)", row),
                )
                db.execute("CREATE INDEX document_availability ON documents (has_abstract, has_body)")
                for table in ("full_fts", "abstract_fts"):
                    db.execute(f"INSERT INTO {table}({table}) VALUES ('rebuild')")
                    db.execute(f"INSERT INTO {table}({table}, rank) VALUES ('integrity-check', 1)")
                db.execute("INSERT INTO metadata VALUES (?, ?)", ("coverage", json.dumps(coverage, sort_keys=True)))
                db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
        result = {
            **coverage,
            "source_paths": _source_paths(paths),
            "database_sha256": _sha256_file(staged),
            "database_bytes": staged.stat().st_size,
            "sqlite_version": sqlite3.sqlite_version,
        }
        os.link(staged, output)
    return result


_FILE_BACKED_SCHEMA = f"""
    CREATE TABLE documents (
        id INTEGER PRIMARY KEY, pmid TEXT NOT NULL UNIQUE, title TEXT NOT NULL, abstract TEXT NOT NULL,
        body_path TEXT UNIQUE, body_sha256 TEXT, metadata_status TEXT NOT NULL,
        has_abstract INTEGER NOT NULL, has_body INTEGER NOT NULL,
        CHECK ((body_path IS NULL) = (body_sha256 IS NULL))
    );
    CREATE VIEW full_documents AS SELECT id, title, abstract,
        phase3_body(body_path, body_sha256) AS body FROM documents;
    CREATE VIEW abstract_documents AS
        SELECT id, title, abstract FROM documents WHERE has_abstract = 1;
    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE VIRTUAL TABLE full_fts USING fts5(
        title, abstract, body, content='full_documents', content_rowid='id', tokenize='{_TOKENIZER}'
    );
    CREATE VIRTUAL TABLE abstract_fts USING fts5(
        title, abstract, content='abstract_documents', content_rowid='id', tokenize='{_TOKENIZER}'
    );
"""


def _body_files(pmids, directory: Path, source_paths, expected_hash: str, expected_count: int):
    jats, idconv = (json.loads(path.read_bytes()) for path in source_paths)
    jats = jats["map"]
    present = {entry.name for entry in directory.iterdir() if entry.suffix == ".txt"}
    files = {}
    digest = hashlib.sha256()
    for pmid in pmids:
        candidates = {value for value in (jats.get(pmid), idconv.get(pmid)) if value}
        if len(candidates) > 1:
            raise ValueError(f"Conflicting recovered body identifiers for PMID {pmid}")
        if not candidates:
            continue
        pmcid = candidates.pop()
        if not _PMCID.fullmatch(pmcid):
            raise ValueError(f"Invalid recovered PMCID for PMID {pmid}")
        basename = f"{pmcid}.txt"
        if basename in present:
            files[pmid] = basename
            digest.update(f"{pmid}\t{pmcid}\n".encode("ascii"))
    if len(files) != expected_count or len(set(files.values())) != expected_count or digest.hexdigest() != expected_hash:
        raise ValueError("Recovered one-to-one PMID/PMCID mapping differs from its independent pin")
    return files


def _file_bytes(directory: Path, filename: str) -> bytes:
    if not filename.endswith(".txt") or not _PMCID.fullmatch(filename[:-4]):
        raise ValueError("Invalid relative PMCID body filename")
    with os.fdopen(os.open(directory / filename, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        return stream.read()


def _register_body_reader(db, directory: Path):
    def body_text(filename, digest):
        if filename is None and digest is None:
            return ""
        data = _file_bytes(directory, filename)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"External body checksum mismatch: {filename}")
        return data.decode("utf-8")
    db.create_function("phase3_body", 2, body_text)


def _file_coverage_valid(coverage: dict) -> bool:
    counts = ("documents", "abstracts", "full_texts", "returned_pmids", "missing_pmids",
              "not_returned_pmids", "deleted_pmids")
    if (coverage["authenticated"] is not True or coverage["exact_verified"] is not False
            or coverage["rehydrated_verified"] is not True
            or any(type(coverage[key]) is not int or coverage[key] < 0 for key in counts)
            or coverage["returned_pmids"] + coverage["missing_pmids"] != coverage["documents"]
            or coverage["not_returned_pmids"] + coverage["deleted_pmids"] != coverage["missing_pmids"]
            or coverage["abstracts"] > coverage["returned_pmids"] or coverage["full_texts"] > coverage["documents"]
            or not _SHA256.fullmatch(coverage["body_mapping_sha256"])
            or not _SHA256.fullmatch(coverage["metadata_receipt_sha256"])):
        return False
    date.fromisoformat(coverage["rehydration_date"])
    if coverage["scope"] == REHYDRATED_SCOPE:
        return (
            coverage["documents"] == JULY_PINS.documents and coverage["full_texts"] == JULY_PINS.full_texts
            and coverage["pmid_sidecar_sha256"] == JULY_PINS.pmid_sidecar_sha256
            and coverage["body_mapping_sha256"] == JULY_BODY_MAPPING_SHA256
            and coverage["body_cache_sha256"] == JULY_EXTRACTION_BODY_SHA256
        )
    return coverage["scope"].startswith("rehydrated-")


def build_rehydrated_index(
    output: Path, metadata_path: Path, receipt_path: Path, *, paths: CorpusPaths = JULY_PATHS,
    pins: CorpusPins = JULY_PINS, mapping_paths=MAPPING_PATHS, mapping_sha256=JULY_BODY_MAPPING_SHA256,
    body_sha256=JULY_EXTRACTION_BODY_SHA256, progress=False,
) -> dict:
    """Index authenticated current PubMed records and the pinned extraction-era body cohort."""
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    scope = REHYDRATED_SCOPE if pins.scope == _JULY_SCOPE else f"rehydrated-{pins.scope}"
    pmids = _read_pmids(paths.pmid_sidecar, pins)
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    if (receipt.get("scope") != scope or receipt.get("authenticated") is not True
            or receipt.get("requested") != len(pmids) or receipt.get("pmid_sidecar_sha256") != pins.pmid_sidecar_sha256
            or not _SHA256.fullmatch(receipt.get("metadata_sha256") or "")):
        raise ValueError("Metadata receipt does not establish the authenticated pinned cohort")
    if paths.body_root is None:
        raise ValueError("A local body directory is required for file-backed FTS")
    files = _body_files(pmids, paths.body_root, mapping_paths, mapping_sha256, pins.full_texts)
    metadata_digest, body_digest = hashlib.sha256(), hashlib.sha256()
    total = abstracts = bodies = body_bytes = header_bytes = 0
    statuses = {"returned": 0, "deleted": 0, "not_returned": 0}
    start = time.perf_counter_ns()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}.", dir=output.parent) as work:
        staged = Path(work) / "index.sqlite"
        with closing(sqlite3.connect(staged)) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("PRAGMA cache_size=-98304")
            _register_body_reader(db, paths.body_root)
            db.executescript(_FILE_BACKED_SCHEMA)
            with db, metadata_path.open("rb") as source:
                for total, raw in enumerate(source, start=1):
                    metadata_digest.update(raw)
                    row = json.loads(raw)
                    if total > len(pmids) or row.get("pmid") != pmids[total - 1]:
                        raise ValueError(f"Metadata row differs from the pinned PMID order at line {total}")
                    pmid, status = row["pmid"], row["status"]
                    if status not in statuses or row.get("returned") is not (status == "returned"):
                        raise ValueError(f"Unreconciled PubMed status for PMID {pmid}")
                    statuses[status] += 1
                    title = _text(row["title"], field="title", pmid=pmid)
                    abstract = _text(row["abstract"], field="abstract", pmid=pmid)
                    if status != "returned" and (title or abstract):
                        raise ValueError(f"Missing PubMed record contains text: {pmid}")
                    has_abstract = bool(abstract.strip())
                    abstracts += has_abstract
                    header_bytes += len(title.encode()) + len(abstract.encode())
                    filename, checksum, body = files.get(pmid), None, ""
                    if filename:
                        data = _file_bytes(paths.body_root, filename)
                        checksum = hashlib.sha256(data).hexdigest()
                        body = _text(data.decode("utf-8"), field="body", pmid=pmid)
                        if not body.strip():
                            raise ValueError(f"Empty declared body: {filename}")
                        body_digest.update(f"{pmid}\t{filename}\t{checksum}\n".encode("ascii"))
                        body_bytes += len(data)
                        bodies += 1
                    db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?)",
                               (total, pmid, title, abstract, filename, checksum, status, has_abstract, bool(filename)))
                    db.execute("INSERT INTO full_fts(rowid,title,abstract,body) VALUES(?,?,?,?)",
                               (total, title, abstract, body))
                    if has_abstract:
                        db.execute("INSERT INTO abstract_fts(rowid,title,abstract) VALUES(?,?,?)", (total, title, abstract))
                    if progress and total % 25_000 == 0:
                        print(f"Indexed {total:,} documents and {bodies:,} file-backed bodies", file=sys.stderr, flush=True)
                if (total != len(pmids) or bodies != len(files) or body_digest.hexdigest() != body_sha256
                        or metadata_digest.hexdigest() != receipt["metadata_sha256"]):
                    raise ValueError("Metadata or full-text content differs from the authenticated input pins")
                if (abstracts != receipt["nonempty_abstracts"] or total - statuses["returned"] != receipt["missing"]
                        or any(statuses[key] != receipt[key] for key in statuses)):
                    raise ValueError("Metadata reconciliation counts disagree with the fetch receipt")
                coverage = {
                    "scope": scope, "identity_mode": "file_backed", "exact_verified": False, "rehydrated_verified": True,
                    "authenticated": True, "documents": total, "abstracts": abstracts, "full_texts": bodies,
                    "returned_pmids": statuses["returned"], "not_returned_pmids": statuses["not_returned"],
                    "deleted_pmids": statuses["deleted"], "missing_pmids": total - statuses["returned"],
                    "rehydration_date": receipt["rehydration_date"], "metadata_receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
                    "pmid_sidecar_sha256": pins.pmid_sidecar_sha256, "corpus_index_sha256": metadata_digest.hexdigest(),
                    "body_cache_sha256": body_digest.hexdigest(), "body_mapping_sha256": mapping_sha256,
                    "title_abstract_bytes": header_bytes, "full_text_bytes": body_bytes,
                }
                if not _file_coverage_valid(coverage):
                    raise ValueError("Invalid authenticated July rehydration coverage")
                coverage["snapshot_sha256"] = _snapshot_digest(coverage)
                db.execute("CREATE INDEX document_availability ON documents(has_abstract, has_body)")
                for table in ("full_fts", "abstract_fts"):
                    db.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
                    db.execute(f"INSERT INTO {table}({table}) VALUES ('integrity-check')")
                db.execute("INSERT INTO metadata VALUES('coverage',?)", (json.dumps(coverage, sort_keys=True),))
                db.execute(f"PRAGMA user_version={_FILE_SCHEMA_VERSION}")
            if db.execute("PRAGMA freelist_count").fetchone()[0] > db.execute("PRAGMA page_count").fetchone()[0] // 10:
                db.execute("VACUUM")
        result = {
            **coverage, "database_sha256": _sha256_file(staged), "database_bytes": staged.stat().st_size,
            "sqlite_version": sqlite3.sqlite_version, "build_duration_ns": time.perf_counter_ns() - start,
            "source_paths": {"pmid_sidecar": str(paths.pmid_sidecar), "body_root": str(paths.body_root),
                             "metadata": str(metadata_path), "receipt": str(receipt_path),
                             "mapping_sources": [str(path) for path in mapping_paths]},
            "mapping_source_sha256": {str(path): _sha256_file(path) for path in mapping_paths},
        }
        os.link(staged, output)
    volume = os.statvfs(output)
    result["free_after_build_bytes"] = volume.f_bavail * volume.f_frsize
    return result


def _phrases(variants: Sequence[str]) -> tuple[tuple[str, ...], str]:
    if isinstance(variants, str) or any(not isinstance(variant, str) for variant in variants):
        raise ValueError("Provide a sequence of exact phrase variants")
    terms = tuple(dict.fromkeys(variant.strip() for variant in variants))
    if not terms or any("\x00" in term or not any(
        char.isalnum() or unicodedata.category(char) == "Co" for char in term
    ) for term in terms):
        raise ValueError("Each exact phrase variant must have a searchable token")
    expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
    return terms, f"({expression})"


def _highlighted_sentences(marked: str) -> list[tuple[int, int, int, str]]:
    """Recover verbatim source slices that contain a complete FTS phrase hit."""
    head, *parts = marked.split(_START_MARK)
    if not parts:
        return []
    text = [head]
    starts, ends = [], []
    pos = len(head)
    for part in parts:
        match, _, tail = part.partition(_END_MARK)
        starts.append(pos)
        ends.append(pos + len(match))
        text.extend((match, tail))
        pos += len(match) + len(tail)
    source = "".join(text)
    matches = []
    for start, end in segment_sentence_spans(source, backend="rule"):
        first = bisect_left(starts, start)
        after = bisect_left(starts, end, lo=first)
        count = sum(finish <= end for finish in ends[first:after])
        if count:
            matches.append((count, start, end, source[start:end]))
    return matches


class ExactCorpusIndex:
    """Read one validated local index with document counts and immutable source identity."""

    def __init__(
        self,
        path: Path,
        *,
        expected_snapshot_sha256: str | None = None,
        expected_sha256: str | None = None,
        body_root: Path | None = None,
    ):
        path = Path(path).resolve(strict=True)
        if expected_sha256 is not None and (
            not _SHA256.fullmatch(expected_sha256) or _sha256_file(path) != expected_sha256
        ):
            raise ValueError("Database SHA-256 mismatch")
        self._db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            _register_body_reader(self._db, body_root or JULY_PATHS.body_root)
            self._coverage = self._read_coverage(expected_snapshot_sha256)
        except Exception:
            self._db.close()
            raise
        if expected_sha256 is not None:
            self._coverage["database_sha256"] = expected_sha256
        self._count = lru_cache(maxsize=2048)(self._count_documents)

    def _read_coverage(self, expected_snapshot: str | None) -> dict:
        try:
            schema, = self._db.execute("PRAGMA user_version").fetchone()
            raw, = self._db.execute("SELECT value FROM metadata WHERE key='coverage'").fetchone()
            coverage = json.loads(raw)
            digest_fields = (
                "pmid_sidecar_sha256", "corpus_index_sha256", "body_cache_sha256", "snapshot_sha256",
            )
            if schema == _FILE_SCHEMA_VERSION:
                valid_source = coverage["identity_mode"] == "file_backed" and _file_coverage_valid(coverage)
            else:
                valid_source = (
                    schema == _SCHEMA_VERSION and coverage["exact_verified"] is True and coverage["scope"]
                    and coverage["scope"] != REHYDRATED_SCOPE and coverage["identity_mode"] in {"embedded", "separate_cache"}
                )
            if (
                not valid_source
                or any(not _SHA256.fullmatch(coverage[field]) for field in digest_fields)
                or coverage["snapshot_sha256"] != _snapshot_digest(coverage)
                or (expected_snapshot is not None and coverage["snapshot_sha256"] != expected_snapshot)
            ):
                raise ValueError("Invalid or unexpected exact corpus snapshot identity")
            counts = {key: coverage[key] for key in _expected_counts(JULY_PINS)}
            actual = self._db.execute(
                "SELECT count(*), sum(has_abstract), sum(has_body) "
                "FROM documents INDEXED BY document_availability"
            ).fetchone()
            if tuple(counts.values()) != actual:
                raise ValueError("Exact corpus index coverage disagrees with recorded window counts")
            if coverage["scope"] == _JULY_SCOPE and (
                counts != _expected_counts(JULY_PINS)
                or coverage["pmid_sidecar_sha256"] != JULY_PINS.pmid_sidecar_sha256
            ):
                raise ValueError("July v23 exact corpus coverage disagrees with the pinned receipts")
            for table in ("full_fts", "abstract_fts"):
                self._db.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ? LIMIT 1", ('"test"',)).fetchone()
        except (sqlite3.Error, KeyError, TypeError) as error:
            raise ValueError("Missing or unreadable exact corpus snapshot metadata") from error
        return coverage

    @property
    def coverage(self) -> dict:
        return dict(self._coverage)

    def __enter__(self) -> ExactCorpusIndex:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self._count.cache_clear()
        self._db.close()

    def _count_documents(self, expression: str) -> int:
        return self._db.execute("SELECT count(*) FROM full_fts WHERE full_fts MATCH ?", (expression,)).fetchone()[0]

    def co_mentions(self, microbe_variants: Sequence[str], disease_variants: Sequence[str]) -> dict:
        """Count complete-document alias matches, including title metadata and across fields."""
        microbes, microbe_query = _phrases(microbe_variants)
        diseases, disease_query = _phrases(disease_variants)
        microbe_documents = self._count(microbe_query)
        disease_documents = self._count(disease_query)
        both = self._count(f"{microbe_query} AND {disease_query}") if microbe_documents and disease_documents else 0
        return {
            "microbe_variants": list(microbes),
            "disease_variants": list(diseases),
            "microbe_documents": microbe_documents,
            "disease_documents": disease_documents,
            "co_mentions": both,
            "zero_with_both_endpoints_witnessed": both == 0 and bool(microbe_documents and disease_documents),
            "zero_scope": _ZERO_SCOPE,
            "coverage": self.coverage,
        }

    def search(self, variants: Sequence[str], *, window: Literal["full", "abstract"], limit: int = 10) -> list[dict]:
        """Rank documents by window-specific BM25 and return one exact span per PMID.

        Retrieval matches use the abstract and, for the full window, body fields.
        Ties use historical PMID order. Within each document, choose the sentence
        with the most highlighted hits, then earlier fields and offsets. Returned
        half-open offsets count Unicode code points within the indicated field.
        """
        if window not in {"full", "abstract"} or type(limit) is not int or limit < 1:
            raise ValueError("Choose a full or abstract evidence window and a positive integer limit")
        _, phrase_query = _phrases(variants)
        fields = ("abstract", "body") if window == "full" else ("abstract",)
        expression = "{" + " ".join(fields) + "} : " + phrase_query
        table = "full_fts" if window == "full" else "abstract_fts"
        ranked = self._db.execute(
            f"SELECT {table}.rowid, rank FROM {table} WHERE {table} MATCH ? ORDER BY rank, {table}.rowid",
            (expression,),
        )
        highlights = ", ".join(f"highlight({table}, {i}, char(1), char(2))" for i in range(1, len(fields) + 1))
        hits = []
        for row_id, score in ranked:
            pmid, *marked_fields = self._db.execute(
                f"SELECT d.pmid, {highlights} FROM {table} JOIN documents d ON d.id = {table}.rowid "
                f"WHERE {table} MATCH ? AND {table}.rowid = ?",
                (expression, row_id),
            ).fetchone()
            candidates = (
                (-count, field, start, end, quote)
                for field, marked in enumerate(marked_fields)
                for count, start, end, quote in _highlighted_sentences(marked)
            )
            best = min(candidates, default=None)
            if best is None:
                continue
            _, field, start, end, quote = best
            source = fields[field]
            digest = hashlib.sha256(quote.encode("utf-8")).hexdigest()[:16]
            hits.append({
                "evidence_id": f"pmid:{pmid}:{source}:{start}:{end}:{digest}",
                "pmid": pmid,
                "source": source,
                "quote": quote,
                "start": start,
                "end": end,
                "bm25": score,
            })
            if len(hits) == limit:
                break
        return hits


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "build"):
        command = commands.add_parser(name)
        command.add_argument("--pmid-sidecar", type=Path, default=JULY_PATHS.pmid_sidecar)
        command.add_argument("--corpus-index", type=Path, default=JULY_PATHS.corpus_index)
        bodies = command.add_mutually_exclusive_group()
        bodies.add_argument("--body-root", type=Path, default=JULY_PATHS.body_root)
        bodies.add_argument("--embedded-bodies", action="store_true")
        command.add_argument("--corpus-index-sha256", help="Digest from an independent snapshot receipt")
        command.add_argument("--body-cache-sha256", help="Ordered body-cache digest from an independent receipt")
        if name == "build":
            command.add_argument("--database", type=Path, required=True)
    reconstructed = commands.add_parser("build-rehydrated")
    reconstructed.add_argument("--metadata", type=Path, required=True)
    reconstructed.add_argument("--metadata-receipt", type=Path, required=True)
    reconstructed.add_argument("--database", type=Path, required=True)
    reconstructed.add_argument("--receipt", type=Path, required=True)
    search = commands.add_parser("search")
    co_mentions = commands.add_parser("co-mentions")
    for command in (search, co_mentions):
        command.add_argument("--database", type=Path, required=True)
        command.add_argument("--expected-sha256", help="Database digest from the preserved build receipt")
        command.add_argument("--expected-snapshot-sha256", help="Source identity digest from the build receipt")
    search.add_argument("--window", choices=("full", "abstract"), required=True)
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("phrases", nargs="+")
    co_mentions.add_argument("--microbe", action="append", required=True)
    co_mentions.add_argument("--disease", action="append", required=True)
    args = parser.parse_args(argv)

    if args.command == "build-rehydrated":
        if args.receipt.exists() or args.receipt.is_symlink():
            raise FileExistsError(args.receipt)
        result = build_rehydrated_index(args.database, args.metadata, args.metadata_receipt, progress=True)
        with args.receipt.open("x", encoding="utf-8") as receipt:
            receipt.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    elif args.command in {"check", "build"}:
        paths = CorpusPaths(args.pmid_sidecar, args.corpus_index, None if args.embedded_bodies else args.body_root)
        pins = replace(
            JULY_PINS, corpus_index_sha256=args.corpus_index_sha256, body_cache_sha256=args.body_cache_sha256,
        )
        if args.command == "check":
            check = check_corpus(paths, pins)
            print(json.dumps(check, indent=2))
            return 2 if check["blockers"] else 0
        result = build_index(args.database, paths, pins)
    else:
        with ExactCorpusIndex(
            args.database, expected_sha256=args.expected_sha256,
            expected_snapshot_sha256=args.expected_snapshot_sha256,
        ) as index:
            if args.command == "search":
                result = index.search(args.phrases, window=args.window, limit=args.limit)
            else:
                result = index.co_mentions(args.microbe, args.disease)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
