"""Source parsers for the offline grounding mirror.

Each parser reads one public ontology dump and yields ``(NodeClass, surface, curie)``
rows with its CLASS FILTER applied at the source, so the mirror is born clean:

  * ``parse_ncbi_taxdump`` — names.dmp x nodes.dmp; keeps only names whose lineage walks
    to a microbial root (Bacteria/Archaea/Viruses/Viroids/Fungi). The dominant source.
  * ``parse_obo_names`` — GO / MONDO / DOID OBO; term label + EXACT synonyms, namespace-gated,
    obsolete + non-[Term] stanzas skipped.
  * ``parse_chebi_names`` — ChEBI names.tsv (header-driven COMPOUND_ID + NAME).
  * ``parse_hmdb_xml`` — HMDB hmdb_metabolites.xml (streaming iterparse); name + synonyms,
    unified under the cross-referenced ChEBI id when present, else HMDB:accession.
  * ``parse_lipidmaps_sdf`` — lipid maps structure Database SDF (lipids + bile acids); name +
    ';'-split synonyms, unified under the cross-referenced ChEBI id when present, else LIPIDMAPS:LM_ID.
  * ``parse_pubchem_subset`` — PubChem CID<TAB>synonym TSV, restricted to a biologically
    relevant CID allow-list (ChEBI/HMDB-xref'd CIDs) and screened by junk/stopword guards.
  * ``parse_uniprot_tsv`` — UniProt receptor export (Entry + Gene Names); one row per gene token.
  * ``parse_reactome_pathways`` — Reactome ReactomePathways.txt (id<TAB>name<TAB>species);
    Homo sapiens only (R-HSA-... ids).
  * ``parse_wikipathways_gmt`` — WikiPathways GMT; pathway name + WPxxxx id from field 0.

  DOID + HPO reuse ``parse_obo_names`` (no dedicated parser) — see build_grounding_mirror.py.

Metabolite namespace priority (enforced by ingest order in build_grounding_mirror.py):
ChEBI > HMDB > LIPID MAPS > PubChem. HMDB and LIPID MAPS entries carrying a ChEBI xref emit a
``CHEBI:`` CURIE so their surfaces unify under the ChEBI identity rather than splitting it.

The expensive/large parsing lives here, behind narrow signatures, so it is unit-tested on
fixtures (this module) and driven over the real dumps by ``scripts/build_grounding_mirror.py``.
"""
from __future__ import annotations

import csv
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterator, Optional, Union

from src.grounding_normalization import is_signed_inverse
from src.spine_ontology import NodeClass

# Lineage roots that make a taxon "microbial" (same intent as NcbiTaxonAdapter's clade gate).
MICROBIAL_ROOTS: frozenset[int] = frozenset({2, 2157, 10239, 12884, 4751})  # Bacteria, Archaea, Viruses, Viroids, Fungi
# NCBI name classes worth grounding on (recall-bearing, precise). Authority / type-material /
# common / blast names are dropped — noisy and not how the literature refers to a taxon.
NCBI_NAME_CLASSES: frozenset[str] = frozenset(
    {"scientific name", "synonym", "equivalent name", "genbank synonym"}
)
# OBO synonym scopes kept. EXACT only by default — RELATED/BROAD/NARROW drift sense (precision-first).
_OBO_SYNONYM_SCOPES: frozenset[str] = frozenset({"EXACT"})
_SYNONYM_RE = re.compile(r'^synonym:\s*"(?P<text>(?:[^"\\]|\\.)*)"\s+(?P<scope>\w+)')


def _dmp_cells(line: str) -> list[str]:
    """Split an NCBI .dmp row (``a\\t|\\tb\\t|\\t...\\t|``) into trimmed fields."""
    row = line.rstrip("\n")
    if row.endswith("\t|"):
        row = row[:-2]
    return [c.strip() for c in row.split("\t|\t")]


def _parent_map(nodes_dmp) -> dict[int, int]:
    parent: dict[int, int] = {}
    with Path(nodes_dmp).open(encoding="utf-8") as fh:
        for line in fh:
            cells = _dmp_cells(line)
            if len(cells) < 2:
                continue
            try:
                parent[int(cells[0])] = int(cells[1])
            except ValueError:
                continue
    return parent


def _microbial_predicate(parent: dict[int, int]):
    """Memoized: True iff walking ``taxid``'s parent chain reaches a microbial root. Fail-closed
    (a broken/looping chain that never hits a root → False)."""
    cache: dict[int, bool] = {}

    def is_microbial(taxid: int) -> bool:
        chain: list[int] = []
        cur = taxid
        seen: set[int] = set()
        result = False
        while True:
            if cur in cache:
                result = cache[cur]
                break
            if cur in MICROBIAL_ROOTS:
                result = True
                break
            if cur in seen:
                result = False
                break
            seen.add(cur)
            nxt = parent.get(cur)
            if nxt is None or nxt == cur:
                result = False
                break
            chain.append(cur)
            cur = nxt
        for t in chain:
            cache[t] = result
        cache[taxid] = result
        return result

    return is_microbial


def parse_ncbi_taxdump(names_dmp, nodes_dmp, *, name_classes=NCBI_NAME_CLASSES) -> Iterator[tuple]:
    """Yield ``(MICROBE, name, "NCBITaxon:<id>")`` for every kept name of a microbial taxon."""
    is_microbial = _microbial_predicate(_parent_map(nodes_dmp))
    with Path(names_dmp).open(encoding="utf-8") as fh:
        for line in fh:
            cells = _dmp_cells(line)
            if len(cells) < 4:
                continue
            taxid_s, name_txt, name_class = cells[0], cells[1], cells[3]
            if name_class not in name_classes or not name_txt:
                continue
            try:
                taxid = int(taxid_s)
            except ValueError:
                continue
            if not is_microbial(taxid):
                continue
            yield (NodeClass.MICROBE, name_txt, f"NCBITaxon:{taxid}")


def parse_obo_names(obo_path, *, namespace: str, node_class: NodeClass,
                    synonym_scopes=_OBO_SYNONYM_SCOPES,
                    include_broad_scopes: bool = False,
                    obo_namespaces: "set[str] | None" = None) -> Iterator[tuple]:
    """Yield ``(node_class, surface, "<NAMESPACE>:<id>")`` for each [Term] whose id is in
    ``namespace`` and not obsolete — surface = term name + kept-scope synonyms.

    ``obo_namespaces`` restricts emission to terms whose OBO ``namespace:``
    line is in the given set. **This closes a root-cause defect, not a nicety.**

     THE DEFECT. ``namespace`` filters the CURIE PREFIX (``"GO"`` -> ``GO:``). It has NEVER
    looked at the OBO's own ``namespace:`` field. ``scripts/build_grounding_mirror.py`` therefore
    ingested the ENTIRE Gene Ontology as ``NodeClass.PATHWAY``:

        biological_process   24,136 CURIEs / 72,764 surfaces   (63.1% / 75.6%)
        molecular_function   10,052 CURIEs / 16,529 surfaces   (26.3% / 17.2%)
        cellular_component    4,075 CURIEs /  6,935 surfaces   (10.7% /  7.2%)

    So 36.9% of the mirror's Pathway CURIEs are not processes at all — they are enzyme
    ACTIVITIES ("(+)-borneol dehydrogenase activity") and STRUCTURES ("phosphatidylinositol
    3-kinase complex", "Gram-negative-bacterium-type cell wall").

     Latent, not realized — state it this way or the number is a lie. A full census of
    ``artifacts/merged_v1/spine_edges_verified.jsonl`` (612,606 rows) found **0 of 193,606 served
    Pathway endpoints are MF or CC**: those surfaces simply do not occur in the corpus. This is a
    correctness fix against future ingest, not a repair of shipped damage. The realized damage is
    a different defect (span/vocabulary gaps) measured in
    `an internal audit artifact`.

    Default ``None`` = no OBO-namespace filter, i.e. byte-for-byte the legacy behaviour, so MONDO
    / DOID / HPO callers are unaffected (their OBO namespace fields are single-valued anyway).

    ``include_broad_scopes`` (Lane 1 class 4, default-OFF): when True, widen ingest from EXACT-only
    to also include RELATED/BROAD/NARROW synonyms — more surface variants ground, at some precision
    cost. This is the ONE class that can introduce a POLARITY inversion (an antonym is often a
    RELATED synonym of its base term), so a precision guard drops any broadened synonym in the
    signed-inverse band (e.g. 'intestinal permeability' as a RELATED syn of barrier function
    GO:0030277). Default EXACT-only ingest is byte-for-byte unchanged; the flag is reversible
    (mirror-rebuild only)."""
    prefix = namespace.upper() + ":"
    scopes = set(synonym_scopes)
    if include_broad_scopes:
        scopes |= {"RELATED", "BROAD", "NARROW"}

    def _emit(term_id, names, obsolete, obo_ns):
        if term_id and not obsolete and term_id.upper().startswith(prefix):
            # OBO-namespace gate. A term with no `namespace:` line is EXCLUDED when a filter is
            # active — silently admitting it would reintroduce the whole-ontology ingest this
            # parameter exists to stop.
            if obo_namespaces is not None and obo_ns not in obo_namespaces:
                return
            for n in names:
                if n:
                    yield (node_class, n, term_id)

    in_term = False
    term_id = None
    names: list[str] = []
    obsolete = False
    obo_ns: "str | None" = None
    with Path(obo_path).open(encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if line.startswith("[") and line.endswith("]"):
                if in_term:
                    yield from _emit(term_id, names, obsolete, obo_ns)
                in_term = line == "[Term]"
                term_id, names, obsolete, obo_ns = None, [], False, None
                continue
            if not in_term:
                continue
            if line.startswith("id:"):
                term_id = line[3:].strip()
            elif line.startswith("namespace:"):
                obo_ns = line[10:].strip()
            elif line.startswith("name:"):
                names.append(line[5:].strip())
            elif line.startswith("is_obsolete:") and line.split(":", 1)[1].strip() == "true":
                obsolete = True
            elif line.startswith("synonym:"):
                m = _SYNONYM_RE.match(line)
                if m and m.group("scope") in scopes:
                    text = m.group("text").replace('\\"', '"')
                    # Precision guard (broadened ingest only): never ingest a signed-inverse antonym
                    # as a synonym of its base concept — it would invert edge polarity downstream.
                    if include_broad_scopes and is_signed_inverse(text):
                        continue
                    names.append(text)
    if in_term:
        yield from _emit(term_id, names, obsolete, obo_ns)


def _chebi_curie(compound_id: str) -> str:
    cid = compound_id.strip()
    return cid if cid.upper().startswith("CHEBI:") else f"CHEBI:{cid}"


def parse_chebi_names(names_tsv) -> Iterator[tuple]:
    """Yield ``(METABOLITE, name, "CHEBI:<id>")`` from a ChEBI names TSV (header-driven:
    a COMPOUND_ID-like column + a NAME column)."""
    with Path(names_tsv).open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        fields = {(f or "").strip().upper(): f for f in (reader.fieldnames or [])}
        id_col = fields.get("COMPOUND_ID") or fields.get("CHEBI_ACCESSION") or fields.get("ID")
        name_col = fields.get("NAME")
        if not id_col or not name_col:
            return
        for row in reader:
            cid = (row.get(id_col) or "").strip()
            name = (row.get(name_col) or "").strip()
            if cid and name:
                yield (NodeClass.METABOLITE, name, _chebi_curie(cid))


# ChEBI OBO conjugate-relation line. TWO encodings occur in the wild and BOTH must be recognised:
#   * RO-CURIE (the form used by the current real dump):
#         "relationship: RO:0018034 CHEBI:17968 ! is conjugate acid of butyrate"
#         RO:0018034 == "is conjugate acid of" ; RO:0018033 == "is conjugate base of"
#   * legacy typedef id (older dumps / hand fixtures):
#         "relationship: is_conjugate_acid_of CHEBI:17968"
# A legacy-only regex silently matched 0 lines of the real dump (which is RO-CURIE-only), leaving the
# canonical acid/base fold map EMPTY (the T6 fixture-masked bug). The relation token is captured as-is
# and normalised to a direction via `_CONJUGATE_ACID_RELS` below.
_RO_CONJUGATE_ACID = "RO:0018034"   # is conjugate acid of  (RO:0018033 == is conjugate base of)
_CHEBI_CONJUGATE_RE = re.compile(
    r"^relationship:\s+"
    r"(?P<rel>RO:0018034|RO:0018033|is_conjugate_acid_of|is_conjugate_base_of)\s+"
    r"(?P<target>CHEBI:\d+)"
)
# Relation tokens that mean "this term IS the acid" (so it folds onto its target base). Everything
# else the regex admits (RO:0018033 / is_conjugate_base_of) means "this term is the base".
_CONJUGATE_ACID_RELS: frozenset[str] = frozenset({_RO_CONJUGATE_ACID, "is_conjugate_acid_of"})


def parse_chebi_conjugate_relations(obo_path) -> Iterator[tuple]:
    """Yield ``(acid_curie, base_curie)`` canonical-fold edges from a ChEBI OBO.

    The T6 conjugate-fold map: fold each ACID form onto its conjugate BASE (the anion — the
    physiological / metabolomics-canonical form at pH 7.4, e.g. 'butyric acid' CHEBI:30772 ->
    'butyrate' CHEBI:17968). BOTH relation directions in the OBO are normalized to a single
    acid->base edge, so a downstream ``load_canonical`` never has to reason about direction:

      * ``[Term] id: X ... relationship: is_conjugate_acid_of Y``  -> X is the acid -> ``(X, Y)``
      * ``[Term] id: X ... relationship: is_conjugate_base_of Y``  -> X is the base -> ``(Y, X)``

    Non-``[Term]`` stanzas (e.g. ``[Typedef]``) and obsolete terms are skipped. The fold
    direction (base-canonical) is a documented choice localized to THIS function — flipping it
    (to acid-canonical) is a one-line swap of the tuple order, not a data re-ingest. Salt and
    tautomer folding are deliberately out of scope here (they need ``has_part`` /
    ``is_tautomer_of`` + a canonical-choice policy); they extend via the same ``canonical`` table."""

    def _emit(term_id, obsolete, edges):
        if term_id and not obsolete and term_id.upper().startswith("CHEBI:"):
            for rel, target in edges:
                if rel in _CONJUGATE_ACID_RELS:
                    yield (term_id, target)   # this term is the acid; target is the base
                else:  # conjugate-base relation: this term is the base; target is the acid
                    yield (target, term_id)

    in_term = False
    term_id = None
    obsolete = False
    edges: list[tuple[str, str]] = []
    with Path(obo_path).open(encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if line.startswith("[") and line.endswith("]"):
                if in_term:
                    yield from _emit(term_id, obsolete, edges)
                in_term = line == "[Term]"
                term_id, obsolete, edges = None, False, []
                continue
            if not in_term:
                continue
            if line.startswith("id:"):
                term_id = line[3:].strip()
            elif line.startswith("is_obsolete:") and line.split(":", 1)[1].strip() == "true":
                obsolete = True
            elif line.startswith("relationship:"):
                m = _CHEBI_CONJUGATE_RE.match(line)
                if m:
                    edges.append((m.group("rel"), m.group("target")))
    if in_term:
        yield from _emit(term_id, obsolete, edges)


def _local_tag(tag: str) -> str:
    """Strip an XML namespace prefix: ``{http://www.hmdb.ca}name`` -> ``name``. HMDB ships a
    default namespace; matching on the local tag name makes the parser namespace-robust
    (works on dumps with or without the ``xmlns``)."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def parse_hmdb_xml(xml_path) -> Iterator[tuple]:
    """Yield ``(METABOLITE, surface, curie)`` for every HMDB metabolite entry.

    Streaming parse (``iterparse``) so the multi-GB ``hmdb_metabolites.xml`` never loads
    into memory — each ``<metabolite>`` is processed then cleared. CURIE PREFERENCE: when the
    entry carries a non-empty ``<chebi_id>``, emit ``CHEBI:<id>`` so HMDB surfaces unify under
    the ChEBI identity; otherwise emit ``HMDB:<accession>``. The primary ``<name>`` and every
    ``<synonym>`` become separate surface rows. Tags are matched on their local name, so a
    default ``xmlns="http://www.hmdb.ca"`` (or its absence) is handled transparently."""
    accession = None
    name = None
    chebi_id = None
    synonyms: list[str] = []
    root = None

    for event, elem in ET.iterparse(str(xml_path), events=("start", "end")):
        tag = _local_tag(elem.tag)
        if event == "start":
            if tag == "hmdb" and root is None:
                root = elem
            continue
        # event == "end" from here
        if tag == "accession" and accession is None:
            accession = (elem.text or "").strip()
        elif tag == "name" and name is None:
            name = (elem.text or "").strip()
        elif tag == "chebi_id":
            if chebi_id is None:
                chebi_id = (elem.text or "").strip()
        elif tag == "synonym":
            syn = (elem.text or "").strip()
            if syn:
                synonyms.append(syn)
        elif tag == "metabolite":
            if chebi_id:
                cid = chebi_id
                curie = cid if cid.upper().startswith("CHEBI:") else f"CHEBI:{cid}"
            elif accession:
                curie = f"HMDB:{accession}"
            else:
                curie = None
            if curie:
                for surface in [name, *synonyms]:
                    if surface:
                        yield (NodeClass.METABOLITE, surface, curie)
            # reset per-entry state, release the parsed subtree, and remove from root
            # so the root element does not accumulate refs -> prevents OOM on large dumps.
            accession = name = chebi_id = None
            synonyms = []
            elem.clear()
            if root is not None:
                root.remove(elem)


# An SDF tagged-field header: ">  <NAME>" with arbitrary leading/internal whitespace.
_SDF_TAG_RE = re.compile(r"^>\s*<(?P<tag>[^>]+)>")


def parse_lipidmaps_sdf(sdf_path) -> Iterator[tuple]:
    """Yield ``(METABOLITE, surface, curie)`` for every lipid maps sdf record.

    SDF layout: records are separated by a ``$$$$`` line; each field is a tagged block whose
    header is ``>  <FIELD>`` (variable whitespace) followed by one or more value lines until a
    blank line. CURIE PREFERENCE: when the record carries a non-empty ``CHEBI_ID``, emit
    ``CHEBI:<id>`` so LIPID MAPS surfaces unify under the ChEBI identity (the same unification
    HMDB does); otherwise emit ``LIPIDMAPS:<LM_ID>``. The ``NAME`` plus every ``SYNONYMS`` entry
    (synonym lists are typically ``;``-separated) become separate surface rows."""

    def _curie(fields: dict) -> Optional[str]:
        chebi = (fields.get("CHEBI_ID") or "").strip()
        if chebi:
            return chebi if chebi.upper().startswith("CHEBI:") else f"CHEBI:{chebi}"
        lm = (fields.get("LM_ID") or "").strip()
        return f"LIPIDMAPS:{lm}" if lm else None

    def _surfaces(fields: dict) -> Iterator[str]:
        name = (fields.get("NAME") or "").strip()
        if name:
            yield name
        for syn in (fields.get("SYNONYMS") or "").split(";"):
            syn = syn.strip()
            if syn:
                yield syn

    def _emit(fields: dict) -> Iterator[tuple]:
        curie = _curie(fields)
        if not curie:
            return
        for surface in _surfaces(fields):
            yield (NodeClass.METABOLITE, surface, curie)

    fields: dict[str, str] = {}
    cur_tag: Optional[str] = None
    cur_vals: list[str] = []

    def _flush_tag():
        nonlocal cur_tag, cur_vals
        if cur_tag is not None:
            fields[cur_tag] = " ".join(cur_vals).strip()
        cur_tag, cur_vals = None, []

    with Path(sdf_path).open(encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if line.strip() == "$$$$":
                _flush_tag()
                yield from _emit(fields)
                fields = {}
                continue
            m = _SDF_TAG_RE.match(line)
            if m:
                _flush_tag()
                cur_tag = m.group("tag").strip().upper()
                continue
            if cur_tag is not None:
                if line.strip() == "":
                    _flush_tag()
                else:
                    cur_vals.append(line.strip())
    # tail record without a trailing $$$$
    _flush_tag()
    if fields:
        yield from _emit(fields)


def parse_reactome_pathways(txt_path) -> Iterator[tuple]:
    """Yield ``(PATHWAY, name, "Reactome:<id>")`` from ReactomePathways.txt — a TSV of
    ``stable_id <TAB> name <TAB> species``. Only ``Homo sapiens`` rows are kept (human ids look
    like ``R-HSA-...``); other species are dropped at ingest."""
    with Path(txt_path).open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh, delimiter="\t")
        for row in reader:
            if len(row) < 3:
                continue
            pid, name, species = row[0].strip(), row[1].strip(), row[2].strip()
            if not pid or not name or species != "Homo sapiens":
                continue
            yield (NodeClass.PATHWAY, name, f"Reactome:{pid}")


# WikiPathways GMT field-0 header: "Name%WikiPathways%WPxxxx_rNN%Species".
_WIKIPATHWAYS_ID_RE = re.compile(r"(WP\d+)")


def parse_wikipathways_gmt(gmt_path) -> Iterator[tuple]:
    """Yield ``(PATHWAY, name, "WikiPathways:<WPID>")`` from a WikiPathways GMT file. Each line
    is tab-separated; field 0 is ``Name%WikiPathways%WPxxxx_rNN%Species`` — the human-readable
    pathway name is the text before the first ``%`` and the ``WPxxxx`` id is parsed from the
    third ``%``-segment (the revision suffix ``_rNN`` is stripped).

    Species filter: when a 4th ``%``-segment is present it must be ``Homo sapiens``; lines for
    human-only file), the line is emitted leniently (no false rejection)."""
    with Path(gmt_path).open(encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not line.strip():
                continue
            head = line.split("\t", 1)[0]
            parts = head.split("%")
            name = parts[0].strip()
            wpid = None
            if len(parts) >= 3:
                m = _WIKIPATHWAYS_ID_RE.match(parts[2].strip())
                if m:
                    wpid = m.group(1)
            # Species filter: drop non-human when a species segment is present.
            if len(parts) >= 4:
                species = parts[3].strip()
                if species and species != "Homo sapiens":
                    continue
            if name and wpid:
                yield (NodeClass.PATHWAY, name, f"WikiPathways:{wpid}")


_PUNCT_ONLY = re.compile(r"^[\W_]+$")
# Small common-English-word screen: these are valid PubChem synonyms for elements/compounds
# but are far more likely to appear as ordinary prose, so they false-positive as metabolites.
PUBCHEM_STOPWORDS: frozenset[str] = frozenset(
    {"water", "gold", "lead", "iron", "acid", "salt", "base", "oil", "gas", "light",
     "heavy", "blue", "red", "green", "white", "black", "table", "paper", "line"}
)


def _load_allowed_cids(allowed_cids) -> Optional[set[int]]:
    """Normalize the optional CID allow-list: a set/iterable of CIDs, or a path to a file with
    one CID per line. ``None`` means "no biological filter" (keep all CIDs)."""
    if allowed_cids is None:
        return None
    if isinstance(allowed_cids, (str, Path)):
        cids: set[int] = set()
        with Path(allowed_cids).open(encoding="utf-8") as fh:
            for line in fh:
                tok = line.strip()
                if tok:
                    try:
                        cids.add(int(tok))
                    except ValueError:
                        continue
        return cids
    return {int(c) for c in allowed_cids}


def _pubchem_surface_ok(surface: str) -> bool:
    """Junk guards against PubChem's dirty synonyms: drop too-short, purely-numeric,
    pure-punctuation, and common-English-stopword surfaces (case-insensitive)."""
    if len(surface) < 3:
        return False
    if surface.isdigit():
        return False
    if _PUNCT_ONLY.match(surface):
        return False
    if surface.lower() in PUBCHEM_STOPWORDS:
        return False
    return True


def parse_pubchem_subset(
    *, synonyms_path, allowed_cids: Union[set, str, Path, None] = None
) -> Iterator[tuple]:
    """Yield ``(METABOLITE, surface, "PubChem:CID<n>")`` from a PubChem ``CID-Synonym-filtered``
    style TSV (``CID<TAB>synonym``).

    ``allowed_cids`` (a set/iterable of CIDs or a path to a one-CID-per-line file) restricts the
    output to a biologically relevant subset — pass the CIDs that carry a ChEBI or HMDB xref so
    PubChem only contributes recall for already-curated chemistry. When omitted, every CID is
    kept. Surfaces are screened by ``_pubchem_surface_ok`` (length/numeric/punctuation/stopword
    guards) to keep PubChem's noisy synonym lists from false-positive grounding."""
    allowed = _load_allowed_cids(allowed_cids)
    with Path(synonyms_path).open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh, delimiter="\t")
        for row in reader:
            if len(row) < 2:
                continue
            cid_s, surface = row[0].strip(), row[1].strip()
            if not cid_s or not surface:
                continue
            try:
                cid = int(cid_s)
            except ValueError:
                continue
            if allowed is not None and cid not in allowed:
                continue
            if not _pubchem_surface_ok(surface):
                continue
            yield (NodeClass.METABOLITE, surface, f"PubChem:CID{cid}")


def parse_uniprot_tsv(tsv_path) -> Iterator[tuple]:
    """Yield ``(RECEPTOR, gene, "UniProtKB:<acc>")`` per gene token from a UniProt export
    (Entry + Gene Names columns). The export is assumed pre-filtered to receptors by query."""
    with Path(tsv_path).open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        fields = {(f or "").strip().lower(): f for f in (reader.fieldnames or [])}
        entry_col = fields.get("entry")
        gene_col = fields.get("gene names") or fields.get("gene names (primary)")
        if not entry_col or not gene_col:
            return
        for row in reader:
            acc = (row.get(entry_col) or "").strip()
            genes = (row.get(gene_col) or "").strip()
            if not acc or not genes:
                continue
            for token in genes.split():
                token = token.strip()
                if token:
                    yield (NodeClass.RECEPTOR, token, f"UniProtKB:{acc}")


# HGNC cytokine-LIGAND gene groups (positive-system allow-list, 2026-07-16). A Cytokine node is a
# SECRETED signaling MEDIATOR — so the allow-list names ONLY ligand families and deliberately excludes:
#   * every "*receptor*" group (an IL/chemokine/TNF/IFN receptor is a Receptor, not a Cytokine),
#   * Interferon regulatory factors (IRF1-9 are transcription factors),
#   * Suppressors of cytokine signaling (SOCS — intracellular negative regulators),
#   * Interferon induced transmembrane protein family (antiviral effectors),
#   * Interleukin 1 receptor associated kinase family (IRAK kinases).
# The TGF-beta superfamily is OMITTED here on purpose — it blurs into BMP/GDF morphogens (growth
CYTOKINE_LIGAND_GROUPS: frozenset = frozenset({
    "Interleukins",
    "Interleukin 6 type cytokine family",
    "Chemokine ligands",
    "TAFA chemokine like family",
    "Interferons",
    "Tumor necrosis factor superfamily",
    "Colony stimulating factors",
})

_HGNC_PROTEIN_LOCUS = "gene with protein product"


def parse_hgnc_cytokines(tsv_path, *, allow_groups: frozenset = CYTOKINE_LIGAND_GROUPS) -> Iterator[tuple]:
    """Yield ``(CYTOKINE, surface, curie)`` for every symbol / official name / alias-symbol /
    prev-symbol of an HGNC gene whose ``gene_group`` intersects the cytokine-LIGAND allow-list and
    whose ``locus_type`` is a protein-coding gene.

    CURIE preference: a SINGLE ``uniprot_ids`` value -> ``UniProtKB:<acc>`` (the protein identity —
    matching the 24 pre-existing cytokines and spine_ontology's stated "immune mediators ground to
    UniProt" rule); otherwise the external ``HGNC:<id>`` (also an admitted Cytokine namespace,
    NODE_GROUNDING[CYTOKINE] = UNIPROT/GtoPdb/HGNC). A gene with neither a single UniProt id nor an
    HGNC id is skipped — NOTHING is minted. Receptor/IRF/SOCS/kinase families are excluded by the
    positive-system ``allow_groups`` set, so a chemokine RECEPTOR never enters the Cytokine class.

    Surfaces are yielded RAW (the caller applies ``normalize_surface`` at ingest, exactly like every
    other parser here). Descriptive ``alias_name``/``prev_name`` columns are intentionally NOT emitted
    (they are noisy prose, not how the literature names a mediator)."""
    with Path(tsv_path).open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row in reader:
            if (row.get("locus_type") or "").strip() != _HGNC_PROTEIN_LOCUS:
                continue
            groups = {g.strip() for g in (row.get("gene_group") or "").split("|") if g.strip()}
            if not (groups & allow_groups):
                continue
            uniprots = [u.strip() for u in (row.get("uniprot_ids") or "").split("|") if u.strip()]
            hgnc_id = (row.get("hgnc_id") or "").strip()  # HGNC dumps store this already prefixed "HGNC:1234"
            if len(uniprots) == 1:
                curie = f"UniProtKB:{uniprots[0]}"
            elif hgnc_id:
                curie = hgnc_id if hgnc_id.upper().startswith("HGNC:") else f"HGNC:{hgnc_id}"
            else:
                continue  # no single-protein UniProt id AND no HGNC id -> no admitted target, skip (no mint)
            surfaces = [row.get("symbol"), row.get("name")]
            for col in ("alias_symbol", "prev_symbol"):
                surfaces.extend((row.get(col) or "").split("|"))
            for s in surfaces:
                s = (s or "").strip()
                if s:
                    yield (NodeClass.CYTOKINE, s, curie)
