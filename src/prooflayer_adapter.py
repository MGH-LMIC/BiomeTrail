"""the evidence graph -> ProofLayer source adapter: serve the spine through a re-checkable receipt layer.

Why a subclass exists (the one load-bearing mismatch)
ProofLayer's stock ``Neo4jSourceAdapter`` assumes **NODE-borne provenance**: its
``fetch_evidence`` runs ``config.fetch_by_entities_cypher``, unwraps ONE node per row, and reads
``text_prop`` / ``source_id_prop`` off that node's properties (see the ``prooflayer.neo4j.yaml``
starter: ``match: (n:Evidence)``, ``text_prop: abstract``, ``source_id_prop: pmid``).

The evidence graph's provenance is **EDGE-borne**. Measured against the live graph, a spine node carries
exactly ``{id, name, grounding, taxon_rank}`` — no text, no PMID, no citation. Every claim's
evidence lives on the RELATIONSHIP, in the index-aligned arrays the loader writes
(``scripts/neo4j_load_spine.py::merge_statement``)::

    e.ev_pmids[i]          <-> e.ev_sentences[i]  <-> e.ev_sentence_sha1s[i]

That pairing IS the project's protected novelty: every edge cites a PMID **and** the verbatim
source sentence. Pointed at the spine, the stock adapter returns 0 bundles -> ``NO_EVIDENCE`` ->
``BLOCK`` with an empty ``sources`` list — it reports "no evidence" while 332 fully-cited edges sit
in the graph. The bridge is therefore NOT cosmetic: it re-seats the evidence unit from *node* to
*(pmid, sentence) provenance pair*.

THE MAPPING (the evidence graph provenance pair -> ProofLayer SourceBundle)
ProofLayer's ``SourceBundle`` is ``{source_id, text, snapshot_hash}`` and its grounding primitive
(``rederive_support_label``) labels a claim by whether its entities appear in the union of the
bundles' ``text``. The evidence graph's atomic provenance unit maps onto that with no loss and no invention:

    source_id     := the PMID                       (the citable source)
    text          := the VERBATIM source sentence   (never a distillation/summary)
    snapshot_hash := sha256(verbatim sentence)      (binds the sentence into the receipt hash)

One SourceBundle per **(pmid, sentence) pair**, not per node and not per edge — an edge with 12
supporting PMIDs yields 12 bundles. Grounding then works *because* the surface forms were extracted
FROM that sentence, so the entity text is present in it.

A pair missing either half is DROPPED, never emitted with a blank: a groundable sentence with no
PMID would ground a claim that cannot be cited, which is precisely the failure the provenance rule
exists to forbid. The drop count is reported in the receipt payload (negative-space discipline).

What the receipt carries
``build_spine_receipt`` composes ProofLayer's own orchestration (``build_answer_receipt`` — the
single source of truth for grounding, reason codes, and the verdict grid; we do NOT fork it) and
then attaches the provenance its node-shaped builder has no way to carry:

  * ``receipt.evidence``  — one ``Evidence`` per distinct (PMID, verbatim sentence), quoting the
    sentence in full. The verbatim text is IN the receipt, not merely hashed.
  * ``receipt.payload["claim_provenance"]`` — the claim -> [(pmid, sentence_sha1, edge, tier)]
    LINKAGE (``Evidence`` has no claim_id field, so the linkage would otherwise be lost).
  * ``receipt.transformations`` — an HONEST assurance ladder: the relation extraction is
    ``MODEL_INFERRED`` (an LLM proposed it), the ontology grammar gate is ``RULE_VERIFIED``, and the
    provenance binding is ``SOURCE_BOUND``. We do not claim the edge is formally verified.

Everything above is inside ``ReceiptEnvelope.body_for_hash()``, so it is covered by ``receipt_id``
and tamper-evident under the offline verifier (``prooflayer verify receipt.json --policy ...``).

CONTRACT NOTE (no fork of the prooflayer repo needed)
``prooflayer.cli.adopt.build_adapter`` hardcodes ``Neo4jSourceAdapter``, so the ``prooflayer
verify-answer`` **CLI** cannot instantiate a custom adapter. The Python seam does support it:
``run_verify_answer(answer, adapter, policy, policy_dict, ...)`` takes the adapter as a parameter.
This module therefore drives ProofLayer from Python and leaves the prooflayer repo untouched; the
receipt it writes is re-checkable by the stock ``prooflayer verify`` CLI.

Tunables live in ``src/hyperparams_config.py`` (``HP.ProofLayer`` + ``EVIDENCE_GRAPH_PROOFLAYER_PRIMARY_ONLY``);
paths in ``src/config.py``. The ProofLayer wire format is a frozen contract, never a tunable.
"""
from __future__ import annotations

from typing import Any

from prooflayer.cli.adopt import _entity_present, build_answer_receipt
from prooflayer.core.hashing import hash_text
from prooflayer.core.objects import (
    AssuranceLabel,
    Claim,
    DataOrigin,
    Evidence,
    Transformation,
)
from prooflayer.integrations.neo4j.adapter import Neo4jSourceAdapter
from prooflayer.integrations.neo4j.config import Neo4jConfig, load_config

from src.hyperparams_config import FLAG_DEFAULTS, HP, resolve_flag
from src.spine_graph_queries import assert_read_only

# Vendor fact (STAYS_vendor per the hyperparameter-centralization design): the canonical resolver for
# a PMID. Used only to populate Source.reference so a receipt's citations are clickable.
PUBMED_URL_BASE = "https://pubmed.ncbi.nlm.nih.gov/"

_PRIMARY_ONLY_FLAG = "EVIDENCE_GRAPH_PROOFLAYER_PRIMARY_ONLY"

# Positive enumeration of the retrieval scopes (HP.ProofLayer.EDGE_SCOPE).
#   "endpoints" — an edge cites a claim only if BOTH endpoints are among the claim's entities.
#   "mentions"  — any edge touching any one entity may cite the claim.
_EDGE_SCOPES = frozenset({"endpoints", "mentions"})


def primary_only_enabled(flag: bool | None = None) -> bool:
    """Resolve the primary-only switch: explicit ``flag`` wins; else env (default from the registry)."""
    if flag is not None:
        return bool(flag)
    return resolve_flag(_PRIMARY_ONLY_FLAG, bool(FLAG_DEFAULTS[_PRIMARY_ONLY_FLAG]))


def admissible_provenance_tiers(primary_only: bool | None = None) -> frozenset[str]:
    """The ``e.provenance_tier`` values admissible as receipt evidence (positive enumeration).

    Default ``{PRIMARY, CITED_PROXY}``; ``EVIDENCE_GRAPH_PROOFLAYER_PRIMARY_ONLY`` narrows to ``{PRIMARY}``.
    SECONDARY (attributed-only restatement) is never admissible — its multi-PMID corroboration is
    citation-inflated, which is why the loader diverts it from the primary graph in the first place.
"""
    if primary_only_enabled(primary_only):
        return frozenset({"PRIMARY"})
    return frozenset(HP.ProofLayer.ADMISSIBLE_PROVENANCE_TIERS)


# The EDGE-borne evidence query. Read-only + fully parameterized (enforced by assert_read_only, the
# same guard the rest of the spine query layer runs under).
#
# UNWIND over the index-aligned arrays is what turns ONE edge into N (pmid, sentence) SourceBundles.
#
# $require_both is the EDGE_SCOPE knob in Cypher: when true an edge qualifies only if BOTH endpoints
# are among the claim's entities (the edge IS the claim), so the claim "LPS activates TLR4" cannot be
# "cited" by a sentence that merely mentions LPS while asserting something else entirely. When false
# (a <2-entity claim, where no edge can have both endpoints in the set) any touching edge qualifies.
#
# coalesce(e.provenance_tier, 'PRIMARY') is deliberate: the pre-elastic-provenance served graph
# carries no provenance_tier property, and a bare `null IN $tiers` would silently drop EVERY legacy
# edge. 'PRIMARY' mirrors the loader's own default for un-tagged evidence, so the fallback is
# recall-safe rather than silently destructive.
_FETCH_BY_ENTITIES_CYPHER = (
    "MATCH (a)-[e]->(b) "
    "WITH a, e, b, "
    "     (toLower(a.name) IN $entities OR toLower(a.id) IN $entities) AS src_hit, "
    "     (toLower(b.name) IN $entities OR toLower(b.id) IN $entities) AS dst_hit "
    "WHERE (CASE WHEN $require_both THEN (src_hit AND dst_hit) ELSE (src_hit OR dst_hit) END) "
    "  AND coalesce(e.provenance_tier, 'PRIMARY') IN $tiers "
    "UNWIND range(0, size(coalesce(e.ev_sentences, [])) - 1) AS i "
    "RETURN coalesce(e.ev_pmids, [])[i] AS pmid, "
    "       coalesce(e.ev_sentences, [])[i] AS sentence, "
    "       coalesce(e.ev_sentence_sha1s, [])[i] AS sentence_sha1, "
    "       type(e) AS edge_type, "
    "       a.name AS src_name, a.id AS src_id, "
    "       b.name AS dst_name, b.id AS dst_id, "
    "       coalesce(e.provenance_tier, 'PRIMARY') AS provenance_tier, "
    "       e.strength_tier AS strength_tier "
    "ORDER BY pmid, sentence_sha1, edge_type "
    "LIMIT $limit"
)
assert_read_only(_FETCH_BY_ENTITIES_CYPHER)


def evidence_graph_neo4j_config(uri: str = "bolt://localhost:7687") -> Neo4jConfig:
    """The ``Neo4jConfig`` describing the evidence graph's EDGE-borne evidence shape.

    ``evidence.match`` is a RELATIONSHIP pattern, not a node pattern — that single line is the whole
    node-vs-edge mismatch, stated in config. ``text_prop`` / ``source_id_prop`` name the edge's
    index-aligned arrays rather than scalar node properties.

    ``date_prop`` is declared for contract completeness (``load_config`` requires all six keys
    non-empty) but the evidence graph edges carry NO publication date — only the PMID. This adapter never reads
    it, and a ``STALE_SOURCE`` review tier is therefore NOT derivable today; the policy pack
    (``data/prooflayer_policy.json``) leaves the review tier empty rather than declaring a code that
    can never fire.
"""
    return load_config({
        "connection": {"uri": uri},
        "evidence": {
            "match": "(a)-[e]->(b)",              # EDGE-borne, not (n:Evidence)
            "text_prop": "ev_sentences",           # verbatim source sentences (edge array)
            "source_id_prop": "ev_pmids",          # index-aligned PMIDs (edge array)
            "citation_prop": "citation_context",   # inline reference markers on the evidence
            "date_prop": "pub_date",               # DECLARED, ABSENT on spine edges — never read
            "fetch_by_entities_cypher": _FETCH_BY_ENTITIES_CYPHER,
        },
    })


class EvidenceGraphSourceAdapter(Neo4jSourceAdapter):
    """Reads the evidence graph's EDGE-borne (PMID, verbatim sentence) provenance as ProofLayer evidence.

    Overrides exactly the three methods whose stock behaviour assumes node-borne provenance;
    everything else (session handling, config) is inherited unchanged. This is the subclass seam
    ProofLayer documents: *"Exotic schemas: subclass and override fetch_evidence()."*
"""

    def __init__(self, config: Neo4jConfig, session_factory=None, *,
                 primary_only: bool | None = None, edge_scope: str | None = None):
        super().__init__(config, session_factory=session_factory)
        self._primary_only = primary_only
        scope = (edge_scope or HP.ProofLayer.EDGE_SCOPE).strip().lower()
        if scope not in _EDGE_SCOPES:
            raise ValueError(f"edge_scope must be one of {sorted(_EDGE_SCOPES)}, got {scope!r}")
        self._edge_scope = scope
        # Memo keyed on the normalized entity tuple. ProofLayer's own callers re-fetch the SAME
        # entities repeatedly (doctor runs 3 checks over the same claims; build_spine_receipt composes
        # build_answer_receipt and then re-reads the bundles to bind evidence). Without this, one
        # receipt costs 2x the Cypher round-trips for byte-identical results.
        self._cache: dict[tuple[str, ...], list[dict]] = {}
        # Negative space: (pmid, sentence) pairs seen with a missing half, dropped rather than
        # emitted blank. Surfaced in the receipt payload — a drop is data, not trash.
        self.dropped_incomplete_pairs = 0

    # -- the bridge -----------------------------------------------------------------------------
    def fetch_evidence(self, entities: list[str]) -> list[dict]:
        """One SourceBundle per distinct (PMID, verbatim sentence) pair supporting these entities.

        Returns the ProofLayer ``SourceBundle`` keys (``source_id`` / ``text`` / ``snapshot_hash``)
        plus the evidence graph provenance metadata on the same dict. Extra keys are inert to the ProofLayer
        core (it reads only the three) and carry the edge identity the receipt payload needs.
"""
        norm = tuple(sorted({e.strip().lower() for e in entities if e and e.strip()}))
        if not norm:
            # doctor's connectivity check calls fetch_evidence([]) — must exercise the session and
            # return cleanly rather than raise or fabricate.
            self._get_session()
            return []
        if norm in self._cache:
            return self._cache[norm]

        # EDGE_SCOPE="endpoints": the edge must BE the claim (both endpoints among its entities), so a
        # sentence that merely mentions one entity while asserting a different relation cannot cite it.
        # Degrades to "mentions" for a <2-entity claim, where no edge can have both endpoints in the set.
        require_both = self._edge_scope == "endpoints" and len(norm) >= 2

        rows = self._get_session().run(
            self._config.fetch_by_entities_cypher,
            entities=list(norm),
            tiers=sorted(admissible_provenance_tiers(self._primary_only)),
            require_both=require_both,
            limit=int(HP.ProofLayer.MAX_EVIDENCE_BUNDLES),
        )

        bundles: list[dict] = []
        by_pair: dict[tuple[str, str], dict] = {}
        for row in rows:
            row = dict(row)
            pmid = str(row.get("pmid") or "").strip()
            sentence = str(row.get("sentence") or "").strip()
            if not pmid or not sentence:
                # PROVENANCE RULE: never emit a bundle missing the PMID or the verbatim sentence.
                self.dropped_incomplete_pairs += 1
                continue
            edge = (f"{row.get('src_name')} -[{row.get('edge_type')}]-> {row.get('dst_name')}")
            key = (pmid, sentence)
            if key in by_pair:
                # The same (pmid, sentence) can assert more than one edge (a sentence stating both
                # "X produces Y" and "Y activates Z"). Keep ONE bundle, accumulate the edges.
                if edge not in by_pair[key]["edges"]:
                    by_pair[key]["edges"].append(edge)
                continue
            text_lower = sentence.lower()
            bundle = {
                # --- the ProofLayer SourceBundle contract ---
                "source_id": pmid,
                "text": sentence,
                "snapshot_hash": hash_text(sentence),
                # --- the evidence graph provenance metadata (inert to the core) ---
                "sentence_sha1": str(row.get("sentence_sha1") or ""),
                "edges": [edge],
                "edge_type": row.get("edge_type"),
                "src_id": row.get("src_id"),
                "dst_id": row.get("dst_id"),
                "provenance_tier": row.get("provenance_tier"),
                "strength_tier": row.get("strength_tier"),
                # Which of the REQUESTED entities actually occur in this sentence. Computed with
                # ProofLayer's OWN whole-word rule (_entity_present) rather than a re-implementation,
                # so the evidence we bind can never drift from the spans that drove the grounding
                # label in rederive_support_label.
                "matched_entities": [e for e in norm if _entity_present(e, text_lower)],
            }
            by_pair[key] = bundle
            bundles.append(bundle)

        self._cache[norm] = bundles
        return bundles

    def bind(self, claims: list[Claim], sources: list[dict]) -> list[Evidence]:
        """Bind claims to the VERBATIM SENTENCE that supports them.

        Stock ``bind`` searches for ``claim.value`` verbatim inside the source text — correct when
        the source is an abstract and the claim is a phrase lifted from it, useless here: an evidence graph
        claim ("LPS activates TLR4") is a rendering of an EDGE, and is essentially never a literal
        substring of the sentence the edge was extracted from. The evidence graph evidence quote is the
        source sentence ITSELF, which is the artifact the provenance rule protects.

        A source supports a claim iff at least one of the claim's grounded entities occurs in its
        sentence (``matched_entities``, populated by ``fetch_evidence``). Deduped on
        (source_id, quote) — ``Evidence`` carries no claim_id, so the receipt's evidence list is the
        distinct supporting provenance; the per-claim linkage lives in the receipt payload.
"""
        evidence: list[Evidence] = []
        seen: set[tuple[str, str]] = set()
        for _claim in claims:
            for src in sources:
                if not src.get("matched_entities"):
                    continue
                quote = src.get("text", "")
                key = (src["source_id"], quote)
                if key in seen:
                    continue
                seen.add(key)
                evidence.append(Evidence(
                    source_id=src["source_id"],
                    quote=quote,
                    start_offset=0,
                    end_offset=len(quote),
                    source_hash=src["snapshot_hash"],
                ))
        return evidence

    def provenance_assurance(self, props: dict) -> str:
        """SOURCE_BOUND iff these EDGE properties carry a PMID and a verbatim sentence.

        Stock reads ``citation_prop``/``source_id_prop`` off a NODE's props; an evidence graph node has
        neither, so the inherited method would label every node NOT_VERIFIED. Here ``props`` is an
        EDGE's property map (``e.ev_pmids`` / ``e.ev_sentences``).
"""
        pmids = props.get(self._config.source_id_prop) or []
        sentences = props.get(self._config.text_prop) or []
        bound = bool(any(str(p).strip() for p in pmids) and any(str(s).strip() for s in sentences))
        return AssuranceLabel.SOURCE_BOUND.value if bound else AssuranceLabel.NOT_VERIFIED.value


def build_spine_receipt(
    answer: dict,
    adapter: EvidenceGraphSourceAdapter,
    policy,
    *,
    created_at: str,
    code_version: str,
    data_origin: DataOrigin = DataOrigin.REAL_UNSERVED,
):
    """ProofLayer's answer receipt + the evidence graph provenance its node-shaped builder cannot carry.

    ProofLayer's ``build_answer_receipt`` owns grounding, reason codes, and the (Lean-proven) verdict
    grid — it is called, never re-implemented. We then attach the verbatim sentences, the claim ->
    provenance linkage, and an honest assurance ladder, and re-``finalize()`` so ``receipt_id``
    covers all of it.

    ``data_origin`` defaults to REAL_UNSERVED: the evidence is REAL (real PMIDs, real sentences, from
    the real graph) but is not being served to end users. Leaving it SYNTHETIC would understate the
    data; claiming REAL_SERVED would overclaim it (that tier requires a verifying parent chain — see
    prooflayer PROOF.md).
"""
    receipt = build_answer_receipt(
        answer, adapter, policy, created_at=created_at, code_version=code_version
    )

    evidence: list[Evidence] = []
    seen: set[tuple[str, str]] = set()
    claim_provenance: dict[str, list[dict[str, Any]]] = {}

    for claim_dict in answer.get("claims", []):
        claim_id = claim_dict["claim_id"]
        entities = claim_dict.get("entities", [])
        bundles = adapter.fetch_evidence(entities)  # memoized: no second Cypher round-trip
        supporting = [b for b in bundles if b.get("matched_entities")]

        claim = Claim(
            claim_id=claim_id,
            type=claim_dict.get("type", ""),
            value=claim_dict.get("value", ""),
            criticality=next(
                c.criticality for c in receipt.claims if c.claim_id == claim_id
            ),
        )
        for ev in adapter.bind([claim], supporting):
            key = (ev.source_id, ev.quote)
            if key not in seen:
                seen.add(key)
                evidence.append(ev)

        claim_provenance[claim_id] = [
            {
                "pmid": b["source_id"],
                "source_hash": b["snapshot_hash"],   # joins to Evidence.source_hash
                "sentence_sha1": b["sentence_sha1"],  # joins back to Neo4j e.ev_sentence_sha1s
                "edges": b["edges"],
                "provenance_tier": b["provenance_tier"],
                "strength_tier": b["strength_tier"],
                "matched_entities": b["matched_entities"],
            }
            for b in supporting
        ]

    receipt.evidence = evidence
    receipt.data_origin = data_origin
    # HONEST assurance ladder — what each processing step actually earns (prooflayer PROOF.md
    # Region 3: we do NOT claim the biology is true, only that the gate ran and the citation binds).
    receipt.transformations = [
        Transformation("spine_relation_extraction", AssuranceLabel.MODEL_INFERRED),
        Transformation("ontology_grammar_gate", AssuranceLabel.RULE_VERIFIED),
        Transformation("provenance_binding", AssuranceLabel.SOURCE_BOUND),
    ]
    receipt.payload = {
        "spine": {
            "graph_uri": adapter._config.uri,
            "evidence_unit": "(pmid, verbatim_sentence)",
            "admissible_provenance_tiers": sorted(
                admissible_provenance_tiers(adapter._primary_only)
            ),
            "dropped_incomplete_pairs": adapter.dropped_incomplete_pairs,
        },
        # Evidence has no claim_id field, so WITHOUT this the claim -> (pmid, sentence) linkage —
        # the whole point of the spine — would not survive into the receipt.
        "claim_provenance": claim_provenance,
    }
    # Make the citations resolvable. build_answer_receipt leaves Source.reference blank.
    for source in receipt.sources:
        if not source.reference:
            source.reference = f"{PUBMED_URL_BASE}{source.source_id}/"

    return receipt.finalize()


__all__ = [
    "EvidenceGraphSourceAdapter",
    "evidence_graph_neo4j_config",
    "build_spine_receipt",
    "admissible_provenance_tiers",
    "primary_only_enabled",
    "PUBMED_URL_BASE",
]
