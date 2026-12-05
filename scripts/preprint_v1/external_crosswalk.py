"""Read-only identity projection for the three Phase 2 comparisons."""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from scripts.preprint_v1.identity import canonical_curie, normalize_key


ROOT = Path(__file__).resolve().parents[2]
RELEASE = Path("artifacts/audit/public_release_20261011/byok-v14-release")
GRAPH = RELEASE / "data/graph.sqlite"
SNAPSHOT = RELEASE / "snapshot.json"
GROUNDING = Path("artifacts/grounding")
MIRROR = GROUNDING / "mirror_v23.sqlite"
DUMPS = GROUNDING / "dumps"
TAXONOMY_NAMES = DUMPS / "names.dmp"
CHEBI = DUMPS / "chebi.obo"
HGNC = DUMPS / "hgnc_complete_set.txt"
UNIPROT = DUMPS / "uniprot_human_receptors_v2.tsv"
HMDB = Path("artifacts/external/hmdb_xref_index_20261013.jsonl.gz")
GRAPH_SHA256 = "892172453506f9ac42302353c63b3c7680ceb1fc03c2469aaa88240426ae95b9"
SNAPSHOT_SHA256 = "081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc"
GUT_MICROBES = Path("data/external/gutmgene/Gut Microbe-Microbial metabolite.csv")
GUT_TARGETS = Path("data/external/gutmgene/Microbial metabolite-Host Gene.csv")
MIME_MICROBES = Path("data/external/mimedb/mimedb_microbes_v2.csv")
MIME_COMPOUNDS = Path("data/external/mimedb/mimedb_metabolites_v2.csv")
MINERVA_MICROBES = Path("artifacts/minerva/microbes.csv")

_TAXID = re.compile(r"(?:(?:NCBITaxon|NCBI Taxonomy|taxid|taxon)\s*:\s*)?([0-9]+)", re.I)
_CHEBI = re.compile(r"(?:CHEBI\s*:\s*)?([0-9]+)", re.I)
_HMDB = re.compile(r"(?:HMDB:\s*)?HMDB([0-9]{5,7})", re.I)
_ENTREZ = re.compile(r"(?:(?:NCBIGene|GeneID)\s*:\s*)?([0-9]+)", re.I)
_UNIPROT = re.compile(r"(?:UniProt(?:KB)?:)?([A-Z0-9]{6}|[A-Z0-9]{10})(-[1-9][0-9]*)?", re.I)
_INCHIKEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
_CHEBI_KEY = re.compile(r'property_value: chemrof:inchi_key_string "([A-Z]{14}-[A-Z]{10}-[A-Z])"')
_TAXON_NAMES = {"scientific name", "synonym", "genbank synonym", "equivalent name"}
_EMPTY = {"", "-", "na", "n/a", "none", "null"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_only(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def csv_rows(path: Path):
    csv.field_size_limit(max(csv.field_size_limit(), 2**24))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream, strict=True)


def token(value: str | None) -> str:
    value = (value or "").strip()
    return "" if value.casefold() in _EMPTY else value


def _numeric_id(value: str | None, pattern: re.Pattern, prefix="") -> str | None:
    match = pattern.fullmatch(token(value))
    if match and int(match[1]) > 0:
        return prefix + str(int(match[1]))
    return None


def normalize_taxid(value: str | None) -> str | None:
    return _numeric_id(value, _TAXID, "NCBITaxon:")


def normalize_chebi(value: str | None) -> str | None:
    return _numeric_id(value, _CHEBI, "CHEBI:")


def normalize_hmdb(value: str | None) -> str | None:
    match = _HMDB.fullmatch(token(value))
    if match and int(match[1]) > 0:
        return f"HMDB:HMDB{int(match[1]):07d}"
    return None


def normalize_uniprot(value: str | None) -> str | None:
    match = _UNIPROT.fullmatch(canonical_curie(token(value)) or "")
    if not match or not any(digit.isdigit() for digit in match[1]):
        return None
    return f"UniProtKB:{match[1].upper()}{match[2] or ''}"


def _taxonomy_surface(name: str | None) -> str:
    return normalize_key(token(name)).removesuffix(" (organism)")


@dataclass(frozen=True)
class Match:
    key: str | None
    method: str
    reason: str | None = None


def _unmapped(reason: str) -> Match:
    return Match(None, "unmapped", reason)


@dataclass(frozen=True)
class Node:
    canonical: str
    name: str
    curie: str | None
    primary: str
    roles: frozenset[str]


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str
    lane: str | None


@dataclass(frozen=True)
class Graph:
    nodes: dict[str, Node]
    edges: tuple[Edge, ...]
    schema: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path = ROOT) -> Graph:
        if sha256(root / SNAPSHOT) != SNAPSHOT_SHA256 or sha256(root / GRAPH) != GRAPH_SHA256:
            raise ValueError("Frozen byok-v14 snapshot or graph checksum mismatch")
        snapshot = json.loads((root / SNAPSHOT).read_bytes())
        with closing(read_only(root / GRAPH)) as connection:
            columns = {
                table: [column[1] for column in connection.execute(f"PRAGMA table_info({table})")]
                for table in ("nodes", "edges")
            }
            nodes = {}
            names = {}
            for canonical, name, curie, raw in connection.execute(
                "SELECT canonical, name, grounding, node_json FROM nodes ORDER BY canonical"
            ):
                payload = json.loads(raw)
                primary = payload.get("primary_class") or payload["node_class"]
                roles = frozenset([primary, *payload.get("also_valid_classes", [])])
                nodes[canonical] = Node(canonical, name, curie, primary, roles)
                names[name] = canonical
            edges = tuple(
                Edge(names[src], names[dst], kind, lane)
                for src, dst, kind, lane in connection.execute(
                    "SELECT src, dst, kind, json_extract(render_json, '$.lane') FROM edges ORDER BY id"
                )
            )
        if snapshot["counts"] != {"nodes": len(nodes), "links": len(edges)}:
            raise ValueError("Frozen byok-v14 graph counts disagree with the snapshot")
        if snapshot["files"]["data/graph.sqlite"]["sha256"] != GRAPH_SHA256:
            raise ValueError("The pinned snapshot expects a different graph")
        return cls(nodes, edges, columns)


def _mirror_surfaces(connection, node_class: str, surfaces: Iterable[str]) -> dict[str, str]:
    names = sorted(set(surfaces) - {""})
    result = {}
    for start in range(0, len(names), 500):
        batch = names[start:start + 500]
        parameters = ",".join("?" for _ in batch)
        result.update(connection.execute(
            f"SELECT surface_lower, curie FROM grounding WHERE node_class=? AND surface_lower IN ({parameters})",
            [node_class, *batch],
        ))
    return result


@dataclass(frozen=True)
class Taxonomy:
    ncbi_names: dict[str, dict[str, str]]
    mirror_aliases: dict[str, str]

    @classmethod
    def load(cls, path: Path, requested: set[str], mirror: dict[str, str]) -> Taxonomy:
        matches = defaultdict(dict)
        mirror_ids = {curie for curie in mirror.values() if normalize_taxid(curie) == curie}
        known_ids = set()
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                taxid, name, _, name_kind, _ = line.split("\t|", 4)
                name_kind = name_kind.strip()
                if name_kind not in _TAXON_NAMES:
                    continue
                key = f"NCBITaxon:{taxid}"
                if name_kind == "scientific name" and key in mirror_ids:
                    known_ids.add(key)
                surface = _taxonomy_surface(name)
                if surface in requested:
                    if name_kind == "scientific name" or key not in matches[surface]:
                        matches[surface][key] = name_kind
        return cls(dict(matches), {surface: curie for surface, curie in mirror.items() if curie in known_ids})

    def resolve(self, name: str | None, identifier: str | None = "") -> Match:
        if token(identifier):
            key = normalize_taxid(identifier)
            return Match(key, "provided_ncbitaxon") if key else _unmapped("invalid_or_nonatomic_taxid")
        surface = _taxonomy_surface(name)
        candidates = self.ncbi_names.get(surface, {})
        if len(candidates) == 1:
            key, name_kind = next(iter(candidates.items()))
            return Match(key, "ncbi_scientific_name" if name_kind == "scientific name" else "ncbi_synonym")
        if candidates:
            return _unmapped("ambiguous_taxonomy_name")
        if key := self.mirror_aliases.get(surface):
            return Match(key, "mirror_exact_surface")
        return _unmapped("no_exact_taxonomy_witness" if surface else "missing_taxon")


def _fold(key: str, folds: dict[str, str]) -> str:
    visited = set()
    while key in folds:
        if key in visited:
            raise ValueError(f"Cycle in the frozen conjugate fold at {key}")
        visited.add(key)
        key = folds[key]
    return key


def _chebi_index(path: Path, folds, requested):
    structures = defaultdict(set)
    names = defaultdict(set)
    identifier = name = None
    keys = []
    obsolete = True

    def add_term():
        if identifier and not obsolete:
            key = _fold(identifier, folds)
            if name in requested:
                names[name].add(key)
            for structure in keys:
                structures[structure].add(key)

    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.startswith("["):
                add_term()
                identifier = name = None
                keys = []
                obsolete = line.strip() != "[Term]"
            elif line.startswith("id: CHEBI:"):
                identifier = line[4:].strip()
            elif line.startswith("name: "):
                name = normalize_key(line[6:])
            elif line.startswith("is_obsolete: true"):
                obsolete = True
            elif match := _CHEBI_KEY.match(line):
                keys.append(match[1])
    add_term()
    return structures, names


@dataclass(frozen=True)
class Chemistry:
    folds: dict[str, str]
    hmdb_keys: dict[str, str]
    structure_keys: dict[str, set[str]]
    aliases: dict[str, set[str]]
    hmdb_structures: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, folds: dict[str, str], requested: set[str], mirror: dict[str, str],
             chebi_path: Path | None = None) -> Chemistry:
        chebi_structures, chebi_names = _chebi_index(chebi_path, folds, requested) if chebi_path else ({}, {})
        by_structure = defaultdict(set)
        direct = {}
        hmdb_structures = {}
        name_accessions = defaultdict(set)
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                hmdb = normalize_hmdb(row["hmdb"])
                if not hmdb:
                    raise ValueError("Malformed accession in the local HMDB index")
                if chebi := normalize_chebi(row.get("chebi")):
                    direct[hmdb] = _fold(chebi, folds)
                key = token(row.get("inchikey")).upper()
                if _INCHIKEY.fullmatch(key):
                    hmdb_structures[hmdb] = key
                    by_structure[key].add(hmdb)
                name = normalize_key(row["name"])
                if name in requested:
                    name_accessions[name].add(hmdb)

        hmdb_keys = dict(direct)
        structure_keys = dict(chebi_structures)
        for key, accessions in by_structure.items():
            links = {direct[acc] for acc in accessions if acc in direct} | chebi_structures.get(key, set())
            if len(links) > 1:
                structure_keys[key] = links
                continue
            representative = next(iter(links)) if links else min(accessions)
            structure_keys[key] = {representative}
            for accession in accessions:
                hmdb_keys[accession] = representative

        bare = cls(folds, hmdb_keys, structure_keys, {})
        aliases = dict(chebi_names)
        for name, accessions in name_accessions.items():
            aliases.setdefault(name, set()).update(bare.key(accession) for accession in accessions)
        for surface, curie in mirror.items():
            if key := bare.key(curie):
                aliases.setdefault(surface, set()).add(key)
        return cls(folds, hmdb_keys, structure_keys, aliases, hmdb_structures)

    def key(self, curie: str | None) -> str | None:
        if token(curie).upper().startswith("CHEBI:"):
            if chebi := normalize_chebi(curie):
                return _fold(chebi, self.folds)
        if hmdb := normalize_hmdb(curie):
            return self.hmdb_keys.get(hmdb, hmdb)
        if token(curie).upper().startswith("LIPIDMAPS:"):
            return token(curie).upper()
        return None

    def resolve(self, name="", chebi="", hmdb="", inchikey="") -> Match:
        chebi_id, hmdb_id = normalize_chebi(chebi), normalize_hmdb(hmdb)
        structure = token(inchikey).upper()
        if ((token(chebi) and not chebi_id) or (token(hmdb) and not hmdb_id)
                or (structure and not _INCHIKEY.fullmatch(structure))):
            return _unmapped("invalid_or_nonatomic_chemical_identifier")

        chebi_key, hmdb_key = self.key(chebi_id), self.key(hmdb_id)
        indexed_structure = self.structure_keys.get(structure, set())
        if chebi_key and hmdb_key and hmdb_key.startswith("CHEBI:") and chebi_key != hmdb_key:
            return _unmapped("conflicting_chemical_identifiers")
        accession_structure = self.hmdb_structures.get(hmdb_id)
        if accession_structure and structure and structure != accession_structure:
            same_protonation_family = (
                structure.rsplit("-", 1)[0] == accession_structure.rsplit("-", 1)[0]
                and indexed_structure == self.structure_keys.get(accession_structure) == {hmdb_key}
            )
            if not same_protonation_family:
                return _unmapped("conflicting_chemical_identifiers")
        if explicit := chebi_key or hmdb_key:
            if indexed_structure and explicit not in indexed_structure:
                return _unmapped("conflicting_chemical_identifiers")
            method = "chebi_id" if chebi_key else (
                "hmdb_chebi_xref" if explicit.startswith("CHEBI:") else "hmdb_id"
            )
            return Match(explicit, method)
        if structure:
            if len(indexed_structure) == 1:
                return Match(next(iter(indexed_structure)), "inchikey_xref")
            return _unmapped("ambiguous_full_inchikey" if indexed_structure else "full_inchikey_absent_from_local_index")
        surface = normalize_key(token(name))
        aliases = self.aliases.get(surface, set())
        if len(aliases) == 1:
            return Match(next(iter(aliases)), "mirror_exact_surface")
        return _unmapped("ambiguous_chemical_name" if aliases else "no_exact_chemical_witness")


@dataclass(frozen=True)
class HumanGenes:
    by_entrez: dict[str, set[str]]
    symbols: dict[str, set[str]]
    aliases: dict[str, set[str]]
    proteins: dict[str, set[str]]

    @classmethod
    def load(cls, path: Path, uniprot: Path) -> HumanGenes:
        entrez, symbols, aliases, proteins = (defaultdict(set) for _ in range(4))
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                if row["status"] != "Approved":
                    continue
                key = row["hgnc_id"]
                symbols[normalize_key(row["symbol"])].add(key)
                if identifier := _numeric_id(row["entrez_id"], _ENTREZ):
                    entrez[identifier].add(key)
                for value in (row["alias_symbol"] + "|" + row["prev_symbol"]).split("|"):
                    if value:
                        aliases[normalize_key(value)].add(key)
                for value in row["uniprot_ids"].split("|"):
                    if accession := normalize_uniprot(value):
                        proteins[accession].add(key)
        with uniprot.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                accession = normalize_uniprot(row["Entry"])
                candidates = symbols.get(normalize_key(row["Gene Names (primary)"]))
                if accession and candidates and accession not in proteins:
                    proteins[accession].update(candidates)
        return cls(dict(entrez), dict(symbols), dict(aliases), dict(proteins))

    def resolve(self, name="", identifier="", host="") -> Match:
        host = normalize_key(token(host))
        if host not in {"human", "mouse"}:
            return _unmapped("unknown_host_species")
        entrez = _numeric_id(identifier, _ENTREZ)
        if token(identifier) and not entrez:
            return _unmapped("invalid_or_nonatomic_gene_id")
        candidates = self.by_entrez.get(entrez, set())
        if host == "mouse":
            return _unmapped("human_entrez_in_mouse_record" if candidates else "no_species_specific_mouse_crosswalk")

        surface = normalize_key(token(name))
        official = self.symbols.get(surface, set())
        aliases = self.aliases.get(surface, set())
        if entrez:
            if len(candidates) != 1:
                return _unmapped("human_entrez_absent_or_ambiguous")
            if (official or aliases) and not (candidates & (official | aliases)):
                return _unmapped("conflicting_human_gene_id_and_symbol")
            return Match(next(iter(candidates)), "human_entrez_to_hgnc")
        if len(official or aliases) == 1:
            return Match(next(iter(official or aliases)), "hgnc_symbol" if official else "hgnc_alias")
        return _unmapped("ambiguous_human_gene_symbol" if official or aliases else "no_human_gene_witness")

    def key(self, curie: str | None) -> str | None:
        if token(curie).startswith("EC:"):
            return curie
        if token(curie).startswith("HGNC:"):
            return curie
        if accession := normalize_uniprot(curie):
            candidates = self.proteins.get(accession, set())
            return next(iter(candidates)) if len(candidates) == 1 else accession
        return None


@dataclass(frozen=True)
class Crosswalk:
    taxonomy: Taxonomy
    chemistry: Chemistry
    human_genes: HumanGenes

    @classmethod
    def load(cls, root: Path = ROOT) -> Crosswalk:
        taxon_sources = (
            (GUT_MICROBES, ("Gut Microbiota",)),
            (MIME_MICROBES, ("name",)),
            (MINERVA_MICROBES, ("name", "official_name")),
        )
        chemical_sources = (
            (GUT_MICROBES, "Metabolite"), (GUT_TARGETS, "Metabolite"), (MIME_COMPOUNDS, "name"),
        )
        taxa = {_taxonomy_surface(row[column]) for path, columns in taxon_sources
                for row in csv_rows(root / path) for column in columns}
        metabolites = {normalize_key(token(row[column])) for path, column in chemical_sources
                       for row in csv_rows(root / path)}
        with closing(read_only(root / MIRROR)) as connection:
            folds = dict(connection.execute("SELECT curie, canonical_curie FROM canonical"))
            taxon_aliases = _mirror_surfaces(connection, "Microbe", taxa)
            metabolite_aliases = _mirror_surfaces(connection, "Metabolite", metabolites)
        return cls(
            Taxonomy.load(root / TAXONOMY_NAMES, taxa - {""}, taxon_aliases),
            Chemistry.load(root / HMDB, folds, metabolites - {""}, metabolite_aliases, root / CHEBI),
            HumanGenes.load(root / HGNC, root / UNIPROT),
        )

    def taxon(self, name, identifier="") -> Match:
        return self.taxonomy.resolve(name, identifier)

    def chemical(self, name, chebi="", hmdb="", inchikey="") -> Match:
        return self.chemistry.resolve(name, chebi, hmdb, inchikey)

    def gene(self, name, identifier="", host="") -> Match:
        return self.human_genes.resolve(name, identifier, host)

    def graph_key(self, node: Node, entity_type: str) -> str | None:
        if entity_type == "taxon":
            return normalize_taxid(node.curie)
        if entity_type == "chemical":
            return self.chemistry.key(node.curie)
        if entity_type == "target":
            return self.human_genes.key(node.curie)
        raise ValueError(f"Unknown compared entity type {entity_type!r}")
