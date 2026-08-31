"""Spine relation extraction (pipeline stage 7) — Metabolite->Receptor first.

Turns NER co-occurrence sentences into typed, provenance-bearing ``SpineEdge``s by
generative relation classification on the **verbatim** sentence. The function is
N-sample self-consistency over a temperature schedule (split vote -> REVIEW, unanimous
NONE -> REJECT), BUT the locked production teacher passes a SINGLE greedy sample
(``LOCKED_TEMPERATURES=[TEMPS7[0]]`` in ``scripts/run_spine_batch.py``). At 1 sample the
unanimity test is a no-op (one vote is trivially "unanimous"), so production precision
rests NOT on vote agreement but on: the strict no-background-knowledge prompt, the
deterministic domain-relevance + span-hygiene gates, the ontology grammar +
PMID/verbatim-sentence provenance gate, lexical CURIE grounding, and — for the Outcome
lanes and the CONVERTS relation — the semantic faithfulness/entailment gate. The
multi-sample path stays available for callers that want higher-precision abstention at
N x cost (see the RUN_CONTEXT relation-gate operating-point table).

Design + rationale: `the project documentation`. The microbe->disease engine
(``model_backends``/``relation_fidelity``) is NOT modified — this module reuses only
its exported generic helpers and reimplements the small voting gate.
"""
from __future__ import annotations

import json
import os
import re
import time
import warnings
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple, Optional
from urllib import error as urlerror
from urllib import request as urlrequest

from src.cost_meter import CostMeter
from src.domain_relevance import off_domain_reason
from src.faithfulness_cues import (
    drug_metabolism_namedrop_reason, faithfulness_cue_reason,
    negation_reason, receptor_namedrop_reason, resistance_cue_reason)
from src.grounding_specificity import is_type_error
from src.hyperparams_config import HP, FLAG_DEFAULTS, resolve_flag
from src.model_backends import (
    ProposerVerifierCollusionError, assert_distinct_model_family, build_openai_completion_url,
    extract_openai_message_text, resolve_model_family)
from src.sentence_segmenter import clause_spans, trim_enum_delimiter
from src.span_cleanup import (
    clean_subject_span, is_enzyme_name_substring, is_nonprose_identifier_substring)
from src.spine_ontology import (ALLOWED_EDGES, CONDITION_KINDS, EdgeType, NodeClass, SpineEdge,
                                SpineEntitySpan)
from src.spine_pipeline import emit_edge_specificity_gated

# Verdicts
ACCEPT = "ACCEPT"
REVIEW = "REVIEW"
REJECT = "REJECT"
ENTAIL_REJECT = "ENTAIL_REJECT"   # passed the classification vote but the sentence does not entail the relation
OFF_DOMAIN = "OFF_DOMAIN"         # deterministic domain gate: evidence context is engineered/environmental/plant/food, not microbiome->host
CUE_REJECT = "CUE_REJECT"         # deterministic faithfulness-cue gate: cited sentence carries an FP signature (substrate/hedge/assoc)
RESISTANCE_REJECT = "RESISTANCE_REJECT"  # drug<->microbe lane: cited sentence is an antibiotic-resistance/susceptibility phenotype, not a drug-microbe action
NAMEDROP_REJECT = "NAMEDROP_REJECT"  # Met->Receptor lane: cited sentence only name-drops the receptor (expression/abundance), no stated interaction
DRUG_NAMEDROP_REJECT = "DRUG_NAMEDROP_REJECT"  # Microbe->Drug lane: cited sentence states no metabolic-transformation verb (co-occurrence/abundance/production), not metabolism
NEGATION_REJECT = "NEGATION_REJECT"  # ALL lanes: cited sentence DENIES the relation ("does not activate") -> false positive (Chirumbolo critique #2). Recall-safe: 0/92 gold TRUE-fires.

# A faithfulness gate temperature schedule (small, low-temp) — kept separate from the
# classification TEMPS7 schedule. Unanimous ENTAILED required (precision-first). NOTE: the
# locked teacher passes a single classification sample; this entailment schedule is only
# consulted for the lanes/edge-types the gate is scoped to (Outcome + CONVERTS in the GO config).
ENTAILMENT_TEMPS = HP.Relation.ENTAILMENT_TEMPS

# Classification self-consistency temperature schedule — the relation gate's canonical TEMPS7.
# Single source of truth: run_spine_overnight / pilot_gate_parity / smoke_spine_relation import
# this instead of re-declaring the literal (they used to triplicate it → silent drift risk).
# Value centralised in src/hyperparams_config.py (HP.Relation); public name preserved.
TEMPS7 = HP.Relation.TEMPS7

# Faithfulness-gate SCOPE (positive-system enumeration): the dst node-classes whose
# lanes get the entailment gate when extract_* runs with entailment=True and this set.
# The Outcome lanes are loose ASSOCIATED_WITH co-occurrences that need the semantic
# check (Metabolite->Outcome precision was the spend blocker); the mechanistic lanes
# (Met->Rec, Rec->Pathway, Microbe->Metabolite, Microbe->Drug) are precise enough
# without it, and gating them would add cost + risk recall with no precision payload.
# The production runner passes this; the library default (entailment_lanes=None) gates
# ALL lanes, preserving the original general entailment capability for other callers.
ENTAILMENT_LANES: frozenset = HP.Relation.ENTAILMENT_LANES


# PROPOSER / VERIFIER SPLIT — verifier independence, enforced at CONSTRUCTION
#
# The fiction this ends. Until now every extract path took ONE ``backend`` and used it for BOTH roles:
# ``classify_pair`` (PROPOSE the edge) and ``verify_entailment`` (VERIFY the edge). The same model
# checked its own work, so "independently verified" was a lie — and correlated proposer/verifier error
#
# THE CONTRACT (positive system — the two admissible configurations are ENUMERATED; everything else
# raises):
#   1. ``RelationBackends(proposer=..., verifier=...)`` whose two backends resolve to DIFFERENT model
#      families. This is the production contract. Construction FAILS otherwise — not a warning, not a
#      log line: a `ProposerVerifierCollusionError` before a single token is spent.
#   2. A bare backend WITHOUT a ``model_id`` — i.e. a test double. It issues no API call, spends
#      nothing, and returns a scripted string, so it can neither collude nor cost money.
# A bare REAL backend (one carrying a ``model_id``) running the faithfulness gate is configuration (3)
# — self-verification — and is exactly what must stop being silently possible. It raises.
#
# WHY THE model_id PREDICATE. ``model_id`` is what makes a backend able to call an API: able to spend,
# and able to collude. A backend without one is a fixture. The gate is therefore on the money path,
# which is where it belongs, and the ~20 scripted-double call sites in the suite stay honest and green.


def backend_model_id(backend) -> Optional[str]:
    """The backend's model id, or None for a test double that carries none."""
    model_id = getattr(backend, "model_id", None)
    return model_id if isinstance(model_id, str) and model_id.strip() else None


@dataclass(frozen=True)
class RelationBackends:
    """A PROPOSER + an INDEPENDENT VERIFIER. Construction FAILS on a same-family pair.

    This is the object the paid Stage-B path must be configured with. The independence check is on
    the resolved model FAMILY, never the id string — ``anthropic.claude-haiku-4-5`` and
    ``us.anthropic.claude-opus-4-8`` are different STRINGS but the same weights lineage, and a naive
    string compare would wave that pair straight through (see ``resolve_model_family``).
"""

    proposer: Any
    verifier: Any

    def __post_init__(self) -> None:
        assert_distinct_model_family(
            proposer=backend_model_id(self.proposer),
            verifier=backend_model_id(self.verifier),
            context="RelationBackends",
        )

    @property
    def proposer_family(self) -> str:
        return resolve_model_family(backend_model_id(self.proposer))

    @property
    def verifier_family(self) -> str:
        return resolve_model_family(backend_model_id(self.verifier))


def _proposer(backend):
    """The backend that PROPOSES (classify_pair / classify_type_cite / classify_multi)."""
    return backend.proposer if isinstance(backend, RelationBackends) else backend


def _verifier(backend):
    """The backend that VERIFIES (verify_entailment). Never the proposer, unless it is a test double."""
    return backend.verifier if isinstance(backend, RelationBackends) else backend


def require_independent_verifier(backend, *, context: str = "faithfulness gate") -> None:
    """Guard the VERIFICATION path. Call this ONCE, before the extract loop — a run must fail before
    it spends, not after N pairs.

    Passes for a ``RelationBackends`` (its own constructor already proved independence) and for a test
    double (no ``model_id`` -> no spend, no collusion). RAISES for a bare REAL backend, which would be
    verifying its own proposals.
"""
    if isinstance(backend, RelationBackends):
        return
    model_id = backend_model_id(backend)
    if model_id is None:
        return                                  # scripted test double — nothing to spend, nothing to collude
    raise ProposerVerifierCollusionError(
        f"{context}: backend {model_id!r} is wired as BOTH proposer and verifier — the model would be "
        f"checking its own work, which is not verification (the correlated-error failure named in the "
        f"2026-07-10 PI review, §7.6). Pass RelationBackends(proposer=..., verifier=...) with a verifier "
        f"from a DIFFERENT model family, or disable the faithfulness gate (entailment=False) and stop "
        f"describing the output as independently verified.")


# EDGE-SET DEDUP — idempotent inject
# The week-5 demo emitted DUPLICATE edges with inflated support ("Heme twice" = heme->Nr1d1 BINDS x2)
# because the inject path had no exact-edge dedup. ``edge_identity`` is the GRAPH-STATE identity of an
# edge row: it mirrors, exactly, the key ``neo4j_load_spine.aggregate_edges`` groups on (grounded CURIE
# identity, falling back to the surface name) PLUS the ``(pmid, sentence)`` provenance pair it dedups
# within a group. Two rows with the same identity therefore contribute NOTHING new to the graph — so
# dropping the second is graph-state-preserving by construction, and re-injecting the same Stage-B
# output is a no-op.


def edge_identity(row: dict) -> tuple:
    """The graph-state identity of an edge row (dict form, as written by the Stage-B emit path).

    Keyed on the GROUNDED identity (``src_grounding or src``) so two synonym surfaces that ground to
    the same CURIE are the same edge — the same collapse ``aggregate_edges`` performs — plus the
    ``(pmid, sentence)`` provenance pair, which is the unit of support the loader counts.
"""
    return (
        row.get("src_class"), row.get("src_grounding") or row.get("src"),
        row.get("edge_type"),
        row.get("dst_class"), row.get("dst_grounding") or row.get("dst"),
        row.get("pmid"), row.get("sentence"),
    )


def dedup_edge_rows(rows: Iterable[dict]) -> list[dict]:
    """Drop exact-duplicate edge rows, FIRST occurrence wins (so first-seen display name / grounding
    survive — the same first-seen semantics ``aggregate_edges`` uses for ``src_name``/``dst_name``).
    Order-stable; idempotent (``dedup_edge_rows(dedup_edge_rows(x)) == dedup_edge_rows(x)``)."""
    seen: set = set()
    out: list[dict] = []
    for row in rows:
        key = edge_identity(row)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out

# AUDIT-ONLY lanes (capability != trust): the lane is built + classified (for review/audit), but its
# accepted edges are NOT written to the graph. Drug->Microbe was demoted here after the
# precision probe FIRED the disconfirmation (medgemma proxy on a 40-pair gold set: lane precision 0.19,
# antibiotic-RESISTANCE-confound FP 91.7% — gates were P>=0.85 / resistance-FP<=5%). Re-enable only
# after (1) a deterministic resistance cue-gate + (2) Drug-NER entity cleanup (balance/sham/tyrosine
# leak) land AND a gemini-teacher re-measurement clears the gates. See scripts/probe_drug_microbe_gold.py.
AUDIT_ONLY_LANES: frozenset = HP.Relation.AUDIT_ONLY_LANES

# Both pharmaco directions — the deterministic resistance cue-gate is scoped to these lanes ONLY (a
# resistance/susceptibility/MIC sentence is the taxon-vs-drug phenotype, not a drug<->microbe action).
# Scoping matters: a blanket resistance gate would wrongly kill legitimate "insulin resistance" Outcome
# edges. probe: resistance was 32% of the Drug->Microbe lane and its dominant FP class.
DRUG_MICROBE_LANES: frozenset = frozenset({
    (NodeClass.DRUG, NodeClass.MICROBE), (NodeClass.MICROBE, NodeClass.DRUG)})

# Metabolite->Receptor lane — the receptor interaction-verb gate (ALWAYS on) is scoped here: an edge in
# this lane is kept only if the cited sentence states an interaction (bind/activate/agonist/ligand/...),
# not just the receptor's expression. audit: 'X receptor' name-drops were the lane's FP class.
RECEPTOR_LANE: tuple = (NodeClass.METABOLITE, NodeClass.RECEPTOR)

# Microbe->Drug lane — the drug-metabolism interaction-verb gate (ALWAYS on, mirror of RECEPTOR_LANE) is
# scoped here: an edge is kept only if the cited sentence states a metabolic transformation
# (metabolize/biotransform/degrade/convert/hydrolyze/inactivate/...), not mere co-occurrence/abundance.
# gold: this was the lowest lane at 53% precision; co-occurrence-as-metabolism was the FP class.
DRUG_METABOLISM_LANE: tuple = (NodeClass.MICROBE, NodeClass.DRUG)

# Opt-in mechanistic-lane entailment set — shipped off by default. The mechanistic lanes
# (Microbe->Metabolite, Metabolite->Receptor, Receptor->Pathway, Microbe->Drug) carry the
# faithfulness FPs the precision audit found (wrong-subject, substrate-as-product, indirect
# chain, "respectively" target, negation, cross-feeding), but the Outcome-lane measured result
# does NOT transfer to them — re-enabling the hardened entailment gate here MUST be preceded by
# a fresh stratified gold measurement (entail-reject FP < 5% AND net-F1 >= no-entailment
# baseline). A caller passing this set without ``mechanistic_entailment_ok=True`` gets a loud
# guard-rail warning (see extract_edges_two_pass). The default production teacher never uses it.
MECHANISTIC_ENTAILMENT_LANES: frozenset = HP.Relation.MECHANISTIC_ENTAILMENT_LANES

# ALL-LANES faithfulness scope + its resolver. Reversible by flag.
#
# Why this exists: the comment above says the Outcome-lane result "does NOT transfer" to the
# mechanistic lanes, and the shipped default gated Outcome only. A 40-edge random audit of the
# served slice REFUTED the implicit corollary that the mechanistic lanes are clean enough to skip:
# they still ran ~14% clearly-unfaithful (wrong agent — "activated the gene EXPRESSION of the
# receptor"; control-only mentions; Methods formulas; class->member substitution; indirect chains).
# So the honest scope is: gate everything.
#
# The flag defaults to false so the shipped library behaviour is unchanged and this is a
# reversible opt-in, not a silent widening. Flipping the default is a MEASUREMENT-gated decision:
# the guard-rail in extract_edges_two_pass names the bar (entail-reject FP < 5% AND net-F1 >= the
# no-entailment baseline on a stratified gold subset), and a caller selecting the mechanistic
# lanes must still pass ``mechanistic_entailment_ok=True`` to acknowledge it.
ALL_ENTAILMENT_LANES: frozenset = HP.Relation.ALL_ENTAILMENT_LANES


def resolve_entailment_lanes(lanes=None) -> frozenset:
    """Which dst-classes get the faithfulness gate.

    Explicit ``lanes`` always win (callers stay in control). Otherwise:
      EVIDENCE_GRAPH_ENTAILMENT_ALL_LANES on  -> ALL_ENTAILMENT_LANES  (Outcome + mechanistic)
      unset/off                        -> ENTAILMENT_LANES      (Outcome only, shipped default)
    Read at CALL time, never cached at import, so tests and runs can flip it per-invocation.
"""
    if lanes is not None:
        return frozenset(lanes)
    if resolve_flag("EVIDENCE_GRAPH_ENTAILMENT_ALL_LANES",
                    bool(FLAG_DEFAULTS["EVIDENCE_GRAPH_ENTAILMENT_ALL_LANES"])):
        return ALL_ENTAILMENT_LANES
    return ENTAILMENT_LANES

# Edge types that land in a mechanistic lane (dst_class in MECHANISTIC_ENTAILMENT_LANES),
# DERIVED from the ontology grammar so it can never drift from ALLOWED_EDGES. Used by the
# guard-rail: gating any of these by EDGE TYPE is a mechanistic-lane entailment decision and
# carries the same measurement requirement as gating the lanes themselves.
MECHANISTIC_EDGE_TYPES: frozenset = frozenset(
    et for (_src, et, dst) in ALLOWED_EDGES if dst in MECHANISTIC_ENTAILMENT_LANES)

# Opt-in EDGE-TYPE entailment set — shipped off by default (empty). Positive-system
# enumeration: name the exact edge types whose accepts get the faithfulness gate REGARDLESS
# of dst-lane. The pre-scale GO config gates CONVERTS here — the substrate-as-product reversal
# ("grown on X" / "X was the fermentative product" misread as "microbe converts X"); CONVERTS
# is a Microbe->Metabolite edge, so dst-class scoping alone cannot target it without also
# gating PRODUCES. The discriminators already live in build_entailment_prompt. Like the
# mechanistic lanes, enabling this trips the guard-rail unless mechanistic_entailment_ok=True
# (set only after a stratified-gold measurement: entail-reject FP < 5% AND net-F1 >= baseline).


def _entailment_applies(pair, entailment: bool, entailment_lanes, *,
                        edge_type=None, entailment_edge_types=None) -> bool:
    """Whether the faithfulness gate runs for this pair + edge_type: only when entailment is on
    AND (no lane restriction, OR the pair's dst class is in the restricted lane set, OR the
    edge type is in the gated edge-type set). Edge-type scoping is ADDITIVE to lane scoping — it
    lets one relation (e.g. CONVERTS) be gated without gating its whole dst-lane (PRODUCES)."""
    if not entailment:
        return False
    if entailment_lanes is None or pair.dst_class in entailment_lanes:
        return True
    if edge_type is not None and entailment_edge_types and edge_type in entailment_edge_types:
        return True
    return False


# A signed outcome predicate ("X positively/negatively associated with Y") over-rejects a
# true association whose SIGN is not literally stated — but the faithfulness gate's job is
# to confirm the RELATION is stated, not to re-verify the sign (self-consistency already
# chose it). So the Outcome-lane entailment CLAIM uses the unsigned ASSOCIATED_WITH
# predicate (the emitted edge keeps its signed type). Measured (newlane gold,:
# unsigned vs signed lifted Microbe->Outcome recall 0.55->0.73 (F1 0.71->0.84) and
# Pathway->Outcome F1 0.62->0.71, with Met->Outcome unchanged — strictly >= signed.
_SIGNED_OUTCOME_EDGES: frozenset = frozenset({
    EdgeType.POSITIVELY_ASSOCIATED_WITH, EdgeType.NEGATIVELY_ASSOCIATED_WITH})


def _entailment_claim_type(edge_type: EdgeType) -> EdgeType:
    """The edge type used to phrase the entailment CLAIM. Signed Outcome edges collapse to
    the unsigned ASSOCIATED_WITH so the gate checks 'is the relation stated?' not 'is the
    sign stated?'. All other edge types are claimed verbatim."""
    return EdgeType.ASSOCIATED_WITH if edge_type in _SIGNED_OUTCOME_EDGES else edge_type

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _strip_think(text: str) -> str:
    """Remove a reasoning model's <think>...</think> block (Qwen3 etc.) before parsing,
    including an unclosed/truncated block (max_tokens cut it off). This keeps a predicate
    word that appears *inside* the reasoning from leaking into the label, and makes a
    truncated think fail closed (empty -> the none letter / NOT_ENTAILED)."""
    t = _THINK_RE.sub("", text or "")
    idx = t.lower().find("<think>")
    if idx != -1:
        t = t[:idx]
    return t.strip()


def _is_openai_reasoning_model(model_id: Optional[str]) -> bool:
    """OpenAI reasoning models (gpt-5*, o1/o3/o4*) need ``max_completion_tokens`` +
    ``reasoning_effort`` and reject a custom ``temperature``, unlike standard chat models."""
    m = (model_id or "").lower().split(":", 1)[0]
    return m.startswith(("gpt-5", "o1", "o3", "o4"))


@dataclass(frozen=True)
class PairConfig:
    """Per-pair-type prompt vocabulary + label->EdgeType map. ``options`` is the
    ordered ``(letter, edge_type_or_None, predicate_word, gloss)`` menu; ``gloss``
    uses ``{s}``/``{o}`` slots for the subject/object surface forms."""

    subject_role: str
    object_role: str
    options: tuple[tuple[str, Optional[EdgeType], str, str], ...]


# Active pair-types: Metabolite->Receptor (expanded), Receptor->Pathway, Microbe->Metabolite,
# plus the new Outcome lane (Microbe/Metabolite/Pathway->Outcome) and Drug lane (Microbe->Drug).
PAIR_CONFIG: dict[tuple[NodeClass, NodeClass], PairConfig] = {
    (NodeClass.METABOLITE, NodeClass.RECEPTOR): PairConfig(
        subject_role="metabolite or ligand",
        object_role="host receptor",
        options=(
            ("a", EdgeType.ACTIVATES, "activates", "{s} activates or agonizes {o} (agonist — functional activation)"),
            ("b", EdgeType.BINDS, "binds", "{s} binds to or is a ligand of {o} (physical binding, without a clear activation claim)"),
            # 2026-07-15 PHARMACOLOGY FIX: a receptor is ANTAGONIZED, not "inhibited" (INHIBITS is reserved
            # for enzymes/growth). Both the "inhibits/blocks the receptor" phrasing (option c) AND
            # "antagonizes" (option d) normalize to the ANTAGONIZES edge type — a receptor block IS
            # antagonism. Letters + none-letter unchanged (recall + parser stability); only c's edge-type
            # moved INHIBITS -> ANTAGONIZES. INHIBITS->Receptor is no longer an admissible triple.
            ("c", EdgeType.ANTAGONIZES, "inhibits", "{s} inhibits or blocks {o} (receptor blockade = antagonism)"),
            ("d", EdgeType.ANTAGONIZES, "antagonizes", "{s} antagonizes or is an antagonist/inverse-agonist of {o}"),
            ("e", None, "none", "the sentence does not state that {s} acts on {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.RECEPTOR, NodeClass.PATHWAY): PairConfig(
        subject_role="host receptor",
        object_role="downstream pathway or cellular process",
        options=(
            ("a", EdgeType.TRIGGERS, "triggers", "{s} triggers, initiates, or switches on {o}"),
            ("b", EdgeType.MODULATES, "modulates", "{s} modulates, regulates, or tunes {o} without a clear on/off trigger"),
            ("c", None, "none", "the sentence does not state that {s} acts on {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.MICROBE, NodeClass.METABOLITE): PairConfig(
        subject_role="microbe or taxon",
        object_role="metabolite",
        options=(
            ("a", EdgeType.PRODUCES, "produces", "{s} produces, synthesizes, or generates {o}"),
            ("b", EdgeType.CONVERTS, "converts", "{s} converts or metabolizes a substrate into {o}"),
            ("c", None, "none", "the sentence does not state that {s} produces or converts {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    # 2026-07-09 no-V2 scope enablement: I2 Metabolite->Enzyme (HDAC arm), I1 Host->Enzyme,
    # I6 Metabolite->Metabolite (CONVERTED_TO) + Metabolite->Microbe (SUPPRESSES). Grammar admits
    (NodeClass.METABOLITE, NodeClass.ENZYME): PairConfig(
        subject_role="microbe-derived metabolite or ligand",
        object_role="host enzyme",
        options=(
            ("a", EdgeType.INHIBITS, "inhibits", "{s} inhibits or blocks the activity of {o} (e.g. butyrate inhibits histone deacetylase)"),
            ("b", EdgeType.ACTIVATES, "activates", "{s} activates or stimulates the activity of {o}"),
            ("c", EdgeType.MODULATES, "modulates", "{s} modulates or regulates {o} without a clear inhibit/activate claim"),
            ("d", None, "none", "the sentence does not state that {s} acts on the enzyme {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.HOST, NodeClass.ENZYME): PairConfig(
        subject_role="host organism",
        object_role="host enzyme",
        options=(
            ("a", EdgeType.ENCODES, "encodes", "{s} encodes or expresses the host enzyme {o} (host side of microbial co-metabolism, e.g. host FMO3 finishing TMAO)"),
            ("b", None, "none", "the sentence does not state that {s} encodes {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.METABOLITE, NodeClass.METABOLITE): PairConfig(
        subject_role="substrate metabolite",
        object_role="product metabolite",
        options=(
            ("a", EdgeType.CONVERTED_TO, "converted to", "{s} is converted, transformed, or metabolized into {o} (substrate -> product)"),
            ("b", None, "none", "the sentence does not state that {s} is converted into {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.METABOLITE, NodeClass.MICROBE): PairConfig(
        subject_role="metabolite",
        object_role="microbe or taxon",
        options=(
            ("a", EdgeType.SUPPRESSES, "suppresses", "{s} suppresses, inhibits the growth of, or provides colonization resistance against {o} (e.g. secondary bile acids suppress C. difficile)"),
            ("b", None, "none", "the sentence does not state that {s} suppresses {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    # Task 2: Outcome lane — signed menus for Microbe/Metabolite, unsigned for Pathway
    (NodeClass.MICROBE, NodeClass.OUTCOME): PairConfig(
        subject_role="microbe or taxon",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.POSITIVELY_ASSOCIATED_WITH, "positively associated with",
             "{s} is positively/increasingly associated with {o} — higher {s} with more {o}"),
            ("b", EdgeType.NEGATIVELY_ASSOCIATED_WITH, "negatively associated with",
             "{s} is negatively/inversely associated with {o} — higher {s} with less {o}"),
            ("c", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with {o} but the sentence gives no clear direction"),
            ("d", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.METABOLITE, NodeClass.OUTCOME): PairConfig(
        subject_role="metabolite or ligand",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.POSITIVELY_ASSOCIATED_WITH, "positively associated with",
             "{s} is positively/increasingly associated with {o} — higher {s} with more {o}"),
            ("b", EdgeType.NEGATIVELY_ASSOCIATED_WITH, "negatively associated with",
             "{s} is negatively/inversely associated with {o} — higher {s} with less {o}"),
            ("c", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with {o} but the sentence gives no clear direction"),
            ("d", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.RECEPTOR, NodeClass.OUTCOME): PairConfig(
        subject_role="host receptor or interface",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.POSITIVELY_ASSOCIATED_WITH, "positively associated with",
             "{s} activation/signaling is positively/increasingly associated with {o}"),
            ("b", EdgeType.NEGATIVELY_ASSOCIATED_WITH, "negatively associated with",
             "{s} activation/signaling is negatively/inversely associated with {o} (e.g. {s} activation ameliorates {o})"),
            ("c", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with {o} but the sentence gives no clear direction"),
            ("d", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.PATHWAY, NodeClass.OUTCOME): PairConfig(
        subject_role="biological pathway or process",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with or implicated in {o}"),
            ("b", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    # --- Macromolecular complex lane -------------------------------------------------
    # This entry closes a declared-not-wired defect introduced earlier the same session.
    # Complex was added to ALLOWED_EDGES (the GRAMMAR) on 2026-08-05 with three Complex->Outcome
    # triples, and PAIR_CONFIG (the PRODUCER) was never touched. build_candidate_pairs iterates
    # PAIR_CONFIG, so no Complex pair could ever be built and the class minted **0 endpoints** over
    # two separate 85-paper Stage-A runs AND a 740-paper run.
    #
    # The mis-diagnosis is worth recording, because it was confident and wrong: the zero was
    # attributed to leftmost-longest shadowing (Reactome names a pathway "The NLRP3 inflammasome",
    # WITH the article, 22 chars vs the GO-derived 18). That shadowing is REAL — a full-corpus
    # census found 3,996 of 6,562 occurrences shadowed — but it is NOT why the class was empty.
    # 2,566 spans across 779 papers are genuinely unshadowed, they match as
    # ('Complex', 'GO:0072559'), and they still produced nothing, because there was no producer.
    # an internal audit artifact
    #
    # Menu mirrors Pathway->Outcome exactly: a complex is asserted to be associated with an outcome
    # or it is not. No signed options — the external expert's evidence (E062/E129) is about the
    # entity's KIND, not about polarity, and inventing a signed menu here would be a claim her
    # labels do not support.
    (NodeClass.COMPLEX, NodeClass.OUTCOME): PairConfig(
        subject_role="macromolecular complex (e.g. an inflammasome)",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with or implicated in {o}"),
            ("b", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    # --- Immune-mediator (Cytokine) lane (2026-07-15, $0 prep — wired but INERT until a re-extraction) ---
    # The 7 admissible cytokine triples. Verb menus mirror Metabolite->Receptor and
    # Metabolite->Outcome. NO INHIBITS on the receptor side — a receptor is ANTAGONIZED, not inhibited
    # (2026-07-15 pharmacology fix); "inhibits/blocks the receptor" normalizes to the ANTAGONIZES option.
    (NodeClass.RECEPTOR, NodeClass.CYTOKINE): PairConfig(
        subject_role="host receptor or interface",
        object_role="immune mediator (cytokine / chemokine)",
        options=(
            # *synthesize* it (PRODUCES is reserved for literal Microbe->Metabolite synthesis).
            ("a", EdgeType.INDUCES, "induces",
             "{s} activation/signaling induces the production/expression of {o} (receptor output, e.g. AhR -> IL-22)"),
            ("b", None, "none", "the sentence does not state that {s} induces {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.CYTOKINE, NodeClass.RECEPTOR): PairConfig(
        subject_role="immune mediator (cytokine ligand)",
        object_role="host receptor",
        options=(
            ("a", EdgeType.ACTIVATES, "activates", "{s} activates or agonizes {o} (agonist — functional activation, e.g. IL-10 -> IL-10R)"),
            ("b", EdgeType.BINDS, "binds", "{s} binds to or is a ligand of {o} (physical binding, without a clear activation claim)"),
            ("c", EdgeType.ANTAGONIZES, "antagonizes", "{s} antagonizes, blocks, or inhibits {o} (antagonist / inverse-agonist — receptor blockade)"),
            ("d", None, "none", "the sentence does not state that {s} acts on {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    (NodeClass.CYTOKINE, NodeClass.OUTCOME): PairConfig(
        subject_role="immune mediator (cytokine)",
        object_role="disease, condition, or clinical outcome",
        options=(
            ("a", EdgeType.POSITIVELY_ASSOCIATED_WITH, "positively associated with",
             "{s} is positively/increasingly associated with {o} — higher {s} with more {o}"),
            ("b", EdgeType.NEGATIVELY_ASSOCIATED_WITH, "negatively associated with",
             "{s} is negatively/inversely associated with {o} — higher {s} with less {o}"),
            ("c", EdgeType.ASSOCIATED_WITH, "associated with",
             "{s} is associated with {o} but the sentence gives no clear direction"),
            ("d", None, "none", "the sentence does not state that {s} is associated with {o}, or there is no direct relationship in this sentence"),
        ),
    ),
    # Task 3: Drug lane — pharmacomicrobiomics (dictionary-gated DRUG spans only)
    (NodeClass.MICROBE, NodeClass.DRUG): PairConfig(
        subject_role="microbe or taxon",
        object_role="drug or xenobiotic",
        options=(
            ("a", EdgeType.METABOLIZES, "metabolizes",
             "the sentence states that {s} chemically metabolizes, biotransforms, converts, or "
             "structurally modifies the drug {o} (an enzymatic/chemical transformation of {o})"),
            ("b", EdgeType.INACTIVATES, "inactivates",
             "the sentence states that {s} inactivates, degrades, hydrolyzes, or abolishes the activity of the drug {o}"),
            ("c", None, "none",
             "the sentence does NOT state a chemical transformation of {o} by {s}. Choose this if the "
             "sentence only reports that {s} and {o} co-occur, that {s}'s abundance changes with {o}, "
             "that {s} is grown on or produces {o}, that {o} or its enzyme acts on {s}, or gives no "
             "direct {s}->{o} metabolic relationship"),
        ),
    ),
    # : active drug-intervention lane (pharmacomicrobiomics — the Drug acts ON the Microbe,
    # the reverse of the Microbe->Drug metabolism lane above). Signed-causal by design: INHIBITS
    # (deplete) and PROMOTES (enrich) are kept DISTINCT because drug-induced taxon enrichment
    # (metformin->Akkermansia, PPI->Streptococcus) is mechanism-of-action, not noise — collapsing it
    # into an unsigned MODULATES loses clinically load-bearing direction. MODULATES is the residual
    # (directionless shift). The 'none' option absorbs the two dominant FP classes: bare co-mention,
    # and antibiotic RESISTANCE/susceptibility (the taxon survives the drug — the opposite of inhibition).
    (NodeClass.DRUG, NodeClass.MICROBE): PairConfig(
        subject_role="drug or xenobiotic",
        object_role="microbe or taxon",
        options=(
            ("a", EdgeType.INHIBITS, "inhibits",
             "the drug {s} depletes, suppresses, kills, or reduces the abundance of the microbe {o}"),
            ("b", EdgeType.PROMOTES, "promotes",
             "the drug {s} enriches, increases, or promotes the abundance of the microbe {o}"),
            ("c", EdgeType.MODULATES, "modulates",
             "the drug {s} alters or shifts the abundance of {o} without a stated increase or decrease direction"),
            ("d", None, "none",
             "the sentence does not state that the drug {s} changes the abundance of {o}; they merely "
             "co-occur, OR the sentence is about antibiotic resistance or susceptibility of {o} rather "
             "than {s} acting on it"),
        ),
    ),
    # /D4: protein-role lanes (activated for extraction; ALLOWED_EDGES admitted them at.
    # Reify the opaque Microbe-PRODUCES->Metabolite path through the catalyst, and separate uptake.
    (NodeClass.MICROBE, NodeClass.ENZYME): PairConfig(
        subject_role="microbe or taxon",
        object_role="enzyme or catalytic protein",
        options=(
            ("a", EdgeType.ENCODES, "encodes",
             "the sentence states that {s} encodes, expresses, harbors, carries, or possesses the "
             "enzyme {o} (a gene/protein of this microbe)"),
            ("b", None, "none",
             "the sentence does not state that {s} possesses the enzyme {o}; they merely co-occur, OR "
             "{o} is attributed to a different organism or to the host rather than to {s}"),
        ),
    ),
    (NodeClass.ENZYME, NodeClass.METABOLITE): PairConfig(
        subject_role="enzyme or catalytic protein",
        object_role="metabolite",
        options=(
            ("a", EdgeType.CATALYZES, "catalyzes",
             "the sentence states that the enzyme {s} catalyzes, produces, synthesizes, hydrolyzes, or "
             "converts a substrate into the metabolite {o} (an enzymatic chemical transformation yielding {o})"),
            ("b", None, "none",
             "the sentence does not state that the enzyme {s} acts to produce or transform {o}; they merely "
             "co-occur, OR {o} appears only as part of the enzyme's NAME (e.g. '{o} hydrolase'), not as a product"),
        ),
    ),
    (NodeClass.METABOLITE, NodeClass.TRANSPORTER): PairConfig(
        subject_role="metabolite or small molecule",
        object_role="membrane transporter or carrier",
        options=(
            ("a", EdgeType.TRANSPORTED_BY, "transported by",
             "the sentence states that the metabolite {s} is transported, imported, exported, taken up, "
             "or shuttled across a membrane by the transporter/carrier {o}"),
            ("b", None, "none",
             "the sentence does not state that {o} transports {s}; they merely co-occur, OR {o} carries a "
             "different substrate, OR {s} appears only as part of the transporter's name"),
        ),
    ),
}


@dataclass(frozen=True)
class CandidatePair:
    pmid: str
    sentence: str
    src_class: NodeClass
    src_name: str  # canonical surface form
    dst_class: NodeClass
    dst_name: str
    src_grounding: Optional[str] = None  # verified CURIE for src; threads into the MERGE key
    dst_grounding: Optional[str] = None  # verified CURIE for dst; threads into the MERGE key
    # T9 (domino C-3): deterministic metabolic-direction hint stamped at pairing by the consumption-verb
    # detector when ``build_candidate_pairs(direction_detect=True)``. Carries the direction of matter flow
    # (CONSUMES=uptake vs PRODUCES vs CONVERTS) so a "microbe consumes X" candidate is not mis-typed as a
    # backwards PRODUCES. None (the default) = no deterministic direction signal; the teacher decides.
    edge_type_hint: Optional[EdgeType] = None


@dataclass(frozen=True)
class PairVerdict:
    verdict: str  # ACCEPT | REVIEW | REJECT
    edge_type: Optional[EdgeType]
    labels: list[str]
    votes: dict[str, int]
    unanimous: bool


@dataclass
class ExtractResult:
    edges: list[SpineEdge]
    reviews: list[tuple[CandidatePair, PairVerdict]]
    rejects: list[tuple[CandidatePair, PairVerdict]]
    verdicts: list[tuple[CandidatePair, PairVerdict]]
    # Candidate pairs dropped by the deterministic domain-relevance gate (logged, never silent).
    off_domain: list = field(default_factory=list)
    # Accepted edges in an AUDIT_ONLY lane (Drug->Microbe, probe): logged, NOT written as edges.
    audit_only: list = field(default_factory=list)


_SENTENCE_DOMAIN_GATE_FLAG = "EVIDENCE_GRAPH_SENTENCE_DOMAIN_GATE"


def sentence_domain_gate_enabled() -> bool:
    """THE production authority for whether the SENTENCE-level domain gate may drop a pair.

    Returns False under the 2026-07-26 retirement pin (measured false-drop 43.2% [38.5%, 48.1%],
    n=400 blind, against a 10% bar). A shell export raises a RuntimeWarning and is ignored.

    Audit harnesses that WANT the predicate call ``domain_relevance.off_domain_reason`` directly —
    measuring the gate and gating the pipeline are different acts, and only the second is pinned.
"""
    return resolve_flag(_SENTENCE_DOMAIN_GATE_FLAG, bool(FLAG_DEFAULTS[_SENTENCE_DOMAIN_GATE_FLAG]))


def _pair_off_domain_reason(sentences) -> Optional[str]:
    """Deterministic domain gate over a pair's candidate sentences. Returns a matched
    off-domain cue iff EVERY sentence is off-domain (bias toward KEEP: if any sentence is
    in-domain, the pair is kept and that sentence can carry the provenance). Pre-LLM.

     SETTLED — do not re-open. This SENTENCE-level gate is PINNED OFF, independently of the
    paper-level one. `EVIDENCE_GRAPH_SENTENCE_DOMAIN_GATE` is in ``hyperparams_config.RETIRED_FLAGS``
    (pinned False) on its OWN measurement: **false-drop 43.2% [38.5%, 48.1%], n=400 blind, against a
    10% bar.** ``sentence_domain_gate_enabled()`` is consulted FIRST above, so the ``domain_gate=``
    keyword of the run_* functions is INERT at every call site — including
    ``scripts/astar_emit.py``'s explicit ``domain_gate=True`` — and a shell export warns and is
    ignored. Pinned by ``test_LOCK_the_pin_beats_an_explicit_domain_gate_true``.

     This docstring previously said the opposite and it cost real confusion: it read
    "the ruling's evidence does NOT measure this call site ... treat domain_gate=True as an OPEN,
    operator-gated question". That was true when written and became FALSE when the sentence-level
    gate got its own measurement and its own pin — and nothing updated the text. An agent reading it
    choice on the bake driver's CLI. **A stale docstring on a pinned gate is the doc-code drift class
    the pins exist to end; if the pin moves, this paragraph moves with it.**

    The asymmetry that justified the pin, recorded because it is the reasoning and not just the
    verdict: this gate fires immediately BEFORE the Stage-B RE classifier — in front of the exact
    precision filter that would catch a false keep — while its own false drops are permanent and
    invisible.
"""
    if not sentence_domain_gate_enabled():
        return None
    reasons = [off_domain_reason(s) for s in sentences]
    if reasons and all(r is not None for r in reasons):
        return reasons[0]
    return None


def emit_gate_reason(
    src_class: NodeClass, dst_class: NodeClass, cited_sentence: Optional[str]
) -> Optional[tuple[str, str]]:
    """Deterministic, ALWAYS-ON per-edge emit gates, applied AFTER classification on the CITED
    sentence (the provenance that will be written). Returns ``(verdict_const, reason)`` to REJECT
    the edge, or ``None`` to keep it.

    Single source of truth drift fix): every emit path — the three ``extract_*`` library
    functions AND the async Gemini-batch collector ``run_spine_batch._collect_pass2`` — calls this,
    so a gate added here can never be present in one path and silently missing in another (the exact
    gap that had left the batch spend path ungated). Positive-system scope: the resistance cue-gate
    fires only on the drug<->microbe lanes; the receptor name-drop gate only on the Met->Receptor lane;
    the drug-metabolism verb gate only on the Microbe->Drug lane.

    NEGATION (Chirumbolo critique #2) is ALWAYS-ON across every lane — a DENIED relation is a false
    positive everywhere. HEDGING is deliberately NOT dropped here: it downgrades the Evidence Strength
    tier instead, because ~6.5% of gold TRUE edges are hedged-but-real (see faithfulness_cues)."""
    neg = negation_reason(cited_sentence)
    if neg:
        return (NEGATION_REJECT, neg)
    if (src_class, dst_class) in DRUG_MICROBE_LANES:
        r = resistance_cue_reason(cited_sentence)
        if r:
            return (RESISTANCE_REJECT, r)
    if (src_class, dst_class) == RECEPTOR_LANE:
        n = receptor_namedrop_reason(cited_sentence)
        if n:
            return (NAMEDROP_REJECT, n)
    if (src_class, dst_class) == DRUG_METABOLISM_LANE:
        d = drug_metabolism_namedrop_reason(cited_sentence)
        if d:
            return (DRUG_NAMEDROP_REJECT, d)
    return None


def is_audit_only(src_class: NodeClass, dst_class: NodeClass) -> bool:
    """True if the (src, dst) lane is AUDIT-ONLY — built + classified for review but NEVER written as a
    graph edge (capability != trust). Single source of truth for the demotion so every emit path,
    including the batch collector, enforces it identically (Drug->Microbe today; probe)."""
    return (src_class, dst_class) in AUDIT_ONLY_LANES


def _none_letter(config: PairConfig) -> str:
    return next(opt[0] for opt in config.options if opt[1] is None)


# --- T2 (domino C-2a): clause-scoped, offset-aware provenance binding ---------
# The Design-B axiom "any cited sentence is valid provenance" (L849) is false when two
# entities sit in DIFFERENT clauses of one sentence — the rhizobium-etli mis-chunk: a
# metabolite bound to organism A gets cartesian-paired with organism B named in a later
# clause, and the WHOLE sentence is stamped as provenance. With provenance_scope="clause"
# a pair is emitted only if a src occurrence and a dst occurrence share a clause, and the
# provenance becomes that MINIMAL clause. Default ("sentence") reproduces legacy exactly.
_PROVENANCE_SCOPES = ("sentence", "clause")


def _resolve_provenance_scope(scope: Optional[str]) -> str:
    """None -> env ``EVIDENCE_GRAPH_PROVENANCE_SCOPE`` (default ``"sentence"`` = legacy).
    An unrecognized value falls back to the legacy scope (fail-open on recall)."""
    if scope is None:
        scope = os.environ.get("EVIDENCE_GRAPH_PROVENANCE_SCOPE", "sentence")
    scope = (scope or "").strip().lower()
    return scope if scope in _PROVENANCE_SCOPES else "sentence"


def _valid_offsets(span: SpineEntitySpan, n: int) -> bool:
    return 0 <= span.start < span.end <= n


def _clause_of(bounds: list[tuple[int, int]], offset: int) -> int:
    """Index of the clause tile containing ``offset`` (bounds are gapless/contiguous)."""
    for i, (a, b) in enumerate(bounds):
        if a <= offset < b:
            return i
    return len(bounds) - 1  # offset at/after the final boundary


def _tokens_between(sentence: str, a: SpineEntitySpan, b: SpineEntitySpan) -> int:
    """Word-token count strictly between two spans (0 if they touch or overlap)."""
    lo = min(a.end, b.end)
    hi = max(a.start, b.start)
    if hi <= lo:
        return 0
    return len(re.findall(r"\S+", sentence[lo:hi]))


def _clause_scoped_provenance(
    sentence: str,
    bounds: list[tuple[int, int]],
    src_spans: list[SpineEntitySpan],
    dst_spans: list[SpineEntitySpan],
    *,
    max_pair_tokens: Optional[int],
) -> Optional[str]:
    """Return the minimal-clause provenance for a (src, dst) pair under clause scope,
    or ``None`` to DROP the pair (the two only co-occur across a clause boundary).

    Recall-safe: if either side has NO offset-valid occurrence, keep the pair with the
    full sentence — an offset we cannot read must never silently drop a real pair. Among
    co-clause occurrence pairs, the one with the fewest intervening tokens wins and its
    (whitespace/delimiter-trimmed) clause becomes the provenance."""
    n = len(sentence)
    src_valid = [s for s in src_spans if _valid_offsets(s, n)]
    dst_valid = [d for d in dst_spans if _valid_offsets(d, n)]
    if not src_valid or not dst_valid:
        return sentence  # cannot clause-locate -> conservative keep

    # (token_gap, clause_bounds, src_span, dst_span)
    best: Optional[tuple[int, tuple[int, int], SpineEntitySpan, SpineEntitySpan]] = None
    for s in src_valid:
        si = _clause_of(bounds, (s.start + s.end) // 2)
        for d in dst_valid:
            if si != _clause_of(bounds, (d.start + d.end) // 2):
                continue
            gap = _tokens_between(sentence, s, d)
            if max_pair_tokens is not None and gap > max_pair_tokens:
                continue
            if best is None or gap < best[0]:
                best = (gap, bounds[si], s, d)
    if best is None:
        return None  # cross-clause (or beyond the token window) -> drop
    _, (a, b), s_win, d_win = best
    raw = sentence[a:b]
    # ENDPOINT GUARD. Entity NAMES can CONTAIN a clause delimiter -- "hand, foot,
    # and mouth disease", or WHIM ("warts, hypogammaglobulinemia, infections, and myelokathexis").
    # `clause_spans` cuts on the delimiter without consulting entity offsets, so such a tile can
    # END INSIDE an endpoint. Falling back to the full sentence is the same conservative-keep this
    # function already uses for unreadable offsets above: strictly a provenance widening, never a
    # drop, so the keep/drop decision made above is untouched.
    lo, hi = min(s_win.start, d_win.start), max(s_win.end, d_win.end)
    if lo < a or hi > b:
        return sentence
    # `clause_spans` tiles keep their delimiter run on the TAIL; strip it here, at the one
    # place a tile becomes a stored string. This runs AFTER the keep/drop decision above,
    # so no candidate is added or removed by it (BROKEN #31).
    kept = trim_enum_delimiter(raw)
    if not kept:
        return sentence
    # the trim itself must not eat an endpoint either (8 rows in the 8,552,068-row pool).
    if hi > a + raw.find(kept) + len(kept):
        return raw.strip() or sentence
    return kept


# --- T9 (domino C-3): deterministic metabolic-DIRECTION detector ----------------
# The ontology (post-T12) can express three distinct Microbe->Metabolite matter-flow directions —
# PRODUCES (the taxon makes it), CONVERTS (transforms a substrate into it), and the new CONSUMES
# (uptake/removal). Before T9 the pairing stage carried NO direction signal, so a "microbe consumes X"
# sentence was silently treated as the PRODUCES lane (backwards matter flow). This detector reads the
# Governing verb class of the sentence — a verb GRID (three regex categories), generalising over the
# uptake/production/conversion vocabularies rather than enumerating a per-verb deny-list. It returns a
# direction ONLY when exactly one category fires (unambiguous); mixed/absent cues return None and defer
# to the teacher. "metabolizes"/"converts" map to CONVERTS to match the existing CONVERTS gloss
# ("converts or metabolizes a substrate into {o}").
_CONSUMPTION_VERB_RE = re.compile(
    r"\b(?:consum(?:e|es|ed|ing|ption)|takes?\s+up|taken\s+up|took\s+up|uptake|"
    r"utili[sz](?:e|es|ed|ing|ation)|assimilat(?:e|es|ed|ing|ion)|"
    r"catabol(?:i[sz]e|i[sz]es|i[sz]ed|i[sz]ing|ism))\b",
    re.IGNORECASE,
)
_PRODUCTION_VERB_RE = re.compile(
    r"\b(?:produc(?:e|es|ed|ing|tion)|synthesi[sz](?:e|es|ed|ing)|synthesis|"
    r"generat(?:e|es|ed|ing)|secret(?:e|es|ed|ing|ion)|excret(?:e|es|ed|ing|ion)|"
    r"biosynthe(?:si[sz]e|sis)|releas(?:e|es|ed|ing))\b",
    re.IGNORECASE,
)
_CONVERSION_VERB_RE = re.compile(
    r"\b(?:convert(?:s|ed|ing)?|transform(?:s|ed|ing)?|biotransform\w*|"
    r"metaboli[sz](?:e|es|ed|ing))\b",
    re.IGNORECASE,
)


def metabolic_direction(
    sentence: Optional[str], *, src_surface: Optional[str] = None, dst_surface: Optional[str] = None
) -> Optional[EdgeType]:
    """Return the Microbe->Metabolite matter-flow direction the sentence's governing verb states —
    ``EdgeType.CONSUMES`` (uptake), ``PRODUCES``, or ``CONVERTS`` — or ``None`` when the cues are absent
    or mixed (defer to the teacher). ``src_surface``/``dst_surface`` are accepted for future positional
    refinement; the current contract is verb-class at the sentence level. Deterministic; used as an
    advisory hint at pairing, never as a standalone edge."""
    if not sentence:
        return None
    fired = {
        EdgeType.CONSUMES: bool(_CONSUMPTION_VERB_RE.search(sentence)),
        EdgeType.PRODUCES: bool(_PRODUCTION_VERB_RE.search(sentence)),
        EdgeType.CONVERTS: bool(_CONVERSION_VERB_RE.search(sentence)),
    }
    hits = [et for et, on in fired.items() if on]
    return hits[0] if len(hits) == 1 else None  # unambiguous single class only


def _direction_detect_enabled(flag: Optional[bool]) -> bool:
    """None -> env ``EVIDENCE_GRAPH_METABOLIC_DIRECTION`` (default off/legacy). Any of on/1/true enables."""
    if flag is None:
        raw = os.environ.get("EVIDENCE_GRAPH_METABOLIC_DIRECTION", "")
        return raw.strip().lower() in {"1", "on", "true", "yes", "direction"}
    return bool(flag)


def build_candidate_pairs(
    spans: list[SpineEntitySpan], *, sentence: str, pmid: str,
    provenance_scope: Optional[str] = None, max_pair_tokens: Optional[int] = None,
    direction_detect: Optional[bool] = None,
) -> list[CandidatePair]:
    """Emit one candidate per admissible (src, dst) by spine grammar — direction
    fixed by the pair-type — deduped by canonical name. Only pair-types present in
    ``PAIR_CONFIG`` are active (Met->Rec this pass).

    ``provenance_scope`` (None -> env ``EVIDENCE_GRAPH_PROVENANCE_SCOPE``, default ``"sentence"``)
    is the T2 knob: ``"clause"`` binds each pair's provenance to the MINIMAL clause the
    two entities share (using ``SpineEntitySpan`` offsets) and DROPS cross-clause
    co-mentions; the legacy ``"sentence"`` value stamps the whole sentence and never
    drops. ``max_pair_tokens`` (clause scope only) additionally drops a same-clause pair
    whose entities are farther than N word-tokens apart.

    ``direction_detect`` (None -> env ``EVIDENCE_GRAPH_METABOLIC_DIRECTION``, default off) is the T9 knob:
    when on, each Microbe->Metabolite candidate is stamped with a deterministic ``edge_type_hint``
    (CONSUMES / PRODUCES / CONVERTS) from the governing verb class of its provenance, so a
    "microbe consumes X" candidate is direction-correct instead of defaulting to a backwards PRODUCES.
    Default-off leaves ``edge_type_hint`` None for every pair (legacy)."""
    scope = _resolve_provenance_scope(provenance_scope)
    detect_direction = _direction_detect_enabled(direction_detect)
    by_class: dict[NodeClass, list[str]] = defaultdict(list)
    seen: dict[NodeClass, set[str]] = defaultdict(set)
    # (class, canonical) -> first NON-None grounding seen (the verified CURIE that
    # threads into the Neo4j MERGE key). First non-None wins so an early ungrounded
    # mention does not mask a later grounded one for the same canonical.
    grounding: dict[tuple[NodeClass, str], Optional[str]] = {}
    # (class, canonical) -> the occurrence spans (with offsets); only under clause scope.
    occ: dict[tuple[NodeClass, str], list[SpineEntitySpan]] = defaultdict(list)
    for span in spans:
        # later-44c: skip a Metabolite/Drug span that is the substrate-name PREFIX of an enzyme
        # name ('salicylate' in 'salicylate hydroxylase') — it is part of an ENZYME mention, not a
        # standalone entity. Defense-in-depth with run_stage_a_pairs._to_spine_spans.
        if span.node_class in (NodeClass.METABOLITE, NodeClass.DRUG) and is_enzyme_name_substring(
            sentence, span.start, span.end
        ):
            continue
        # 2026-07-20: a span inside a URL or an accession/catalog code is a character coincidence,
        # not a mention. ALL classes (a URL swallows organisms and receptors too, e.g. `sph`/`edu`
        # in a harvard.edu path). Measured: 0 net-new false-drops on the 305 gold TRUE rows.
        if is_nonprose_identifier_substring(sentence, span.start, span.end):
            continue
        if span.canonical not in seen[span.node_class]:
            seen[span.node_class].add(span.canonical)
            by_class[span.node_class].append(span.canonical)
        gkey = (span.node_class, span.canonical)
        if grounding.get(gkey) is None and span.grounding is not None:
            grounding[gkey] = span.grounding
        else:
            grounding.setdefault(gkey, None)
        if scope == "clause":
            occ[gkey].append(span)

    # Clause tiling computed once per sentence (offset-based, gapless) under clause scope.
    bounds = clause_spans(sentence) if scope == "clause" else None

    pairs: list[CandidatePair] = []
    for (src_class, dst_class) in PAIR_CONFIG:
        for src_name in by_class.get(src_class, []):
            for dst_name in by_class.get(dst_class, []):
                # Same-class lanes (Metabolite->Metabolite CONVERTED_TO) must not pair an entity with
                # ITSELF — a metabolite is not converted to itself. (Cross-class lanes never hit this.)
                if src_class == dst_class and src_name == dst_name:
                    continue
                src_g = grounding.get((src_class, src_name))
                dst_g = grounding.get((dst_class, dst_name))
                # P6 (audit 2026-06-23): drop a pair whose endpoint grounds to a deterministic
                # ontology TYPE error (ChEBI role-subtree / GO cellular-component·molecular-function /
                # taxon-root / disease-root) BEFORE the paid teacher classifies it. These are never
                # valid edges and are ALREADY excluded from the gold (edge_gold_candidate), so it is
                # zero gold/recall impact — it just stops paying to classify pairs the load-step
                # (partition_by_specificity) would divert anyway. An UNGROUNDED endpoint (None) is NOT
                # a type error and is kept (grounding may land later / it is quarantined separately).
                # node_class threaded 2026-08-06: GO cellular_component is a type error for every
                # class EXCEPT Complex, which is the class the ontology puts it in. Without this,
                # the guard silently dropped every Complex pair (see is_type_error's docstring).
                if (is_type_error(src_g, getattr(src_class, "value", src_class))
                        or is_type_error(dst_g, getattr(dst_class, "value", dst_class))):
                    continue
                provenance = sentence
                if scope == "clause" and bounds is not None:
                    provenance = _clause_scoped_provenance(
                        sentence, bounds,
                        occ.get((src_class, src_name), []),
                        occ.get((dst_class, dst_name), []),
                        max_pair_tokens=max_pair_tokens,
                    )
                    if provenance is None:  # cross-clause co-mention -> not valid provenance
                        continue
                hint = None
                if (detect_direction
                        and src_class == NodeClass.MICROBE
                        and dst_class == NodeClass.METABOLITE):
                    hint = metabolic_direction(
                        provenance, src_surface=src_name, dst_surface=dst_name)
                pairs.append(
                    CandidatePair(
                        pmid=pmid, sentence=provenance,
                        src_class=src_class, src_name=src_name,
                        dst_class=dst_class, dst_name=dst_name,
                        src_grounding=src_g,
                        dst_grounding=dst_g,
                        edge_type_hint=hint,
                    )
                )
    return pairs


def microbe_spans(sentence: str, *, extractor) -> list[SpineEntitySpan]:
    """Bridge the model-based microbe NER into spine ``SpineEntitySpan``s so
    Microbe->Metabolite candidates can be built.

    ``extractor`` is duck-typed (``text_ner_minerva.MicrobeExtractor``): a
    ``.extract(sentence)`` returning rows with ``text``/``start``/``end``/``score``.
    Cleans via ``clean_subject_span`` (drops generic terms like "bacteria"),
    preserves verbatim offsets for provenance (``sentence[start:end] == text``),
    and dedups by canonical. UMLS/NCBITaxon grounding is deferred to stage 8.
"""
    out: list[SpineEntitySpan] = []
    seen: set[str] = set()
    for row in extractor.extract(sentence):
        start = int(row.get("start", -1))
        end = int(row.get("end", -1))
        if 0 <= start < end <= len(sentence):
            text = sentence[start:end]
        else:
            text = str(row.get("text") or "")
            start, end = -1, -1
        cleaned, reason = clean_subject_span(text, subject_node_type="Microbe")
        if reason is not None or cleaned is None:
            continue
        canonical = cleaned.canonical
        if canonical in seen:
            continue
        seen.add(canonical)
        out.append(
            SpineEntitySpan(
                text=text, start=start, end=end,
                node_class=NodeClass.MICROBE, canonical=canonical,
                score=float(row.get("score", 1.0)),
            )
        )
    return out


# --- PASS-1 discriminator variants -------------------------------------------------
# entities are correctly grounded and ask only about the SENTENCE. Measured basis: 149/225 = 66.2%
# of gold FALSE rows are grounding_error (Stage-A's job); the relation-level modes sum to 8.9%.
#
# Two variants, because "more explicit" and "cheap-model-friendly" pull in opposite directions and
# only a measurement can settle which wins. Both are ANSWER-TOKEN-AGNOSTIC bodies wrapped here with
# the lane's own none-letter, so PASS-1 and the entailment gate cannot drift apart.
#   "blunt" — ~500 chars. Short enough that a small non-reasoning model can hold it, and ~600 input
#             tokens/call cheaper than "long" at pool scale (8.55M pairs => a real line item).
#   "long"  — ~2,400 chars, the 9 named FP classes from the served-graph audit. More explicit, but
#             every char is paid for on every one of the 8.55M calls.
_PASS1_CHECKS_BLUNT = (
    " The sentence must STATE the relation on its own. It does not state it if the entities merely "
    "co-occur or sit in a list; if the text is a Methods or statistics formula, a variable "
    "definition, or a table/figure fragment; if the relation is negated, or asserted of a DIFFERENT "
    "subject that the named entity is only contrasted with; or if it holds only INDIRECTLY — via a "
    "third entity, via a compound modifier ('X-producing bacteria' states only that those bacteria "
    "produce X, nothing about what the bacteria then do), or via a broader class that merely "
    "contains the entity."
)
_PASS1_CHECKS_LONG = (
    " A relation IS stated when expressed directly OR through standard passive/nominalized phrasing "
    "('production of X', 'X-producing', 'X-derived', 'in an X-dependent manner', 'the receptor of "
    "X'). SCOPE OF THAT ALLOWANCE: such a phrase states ONLY the relation packed inside the phrase, "
    "between the two entities it joins; it does NOT license a relation between one of them and "
    "whatever the phrase as a whole is then said to do. Beyond that, answer {none} if ANY check "
    "fails: (1) SUBJECT/AGENT — the named subject must PERFORM the relation, not merely be acted "
    "upon, and not have it performed by the host, a treatment, or another organism. (2) SUBSTRATE vs "
    "PRODUCT — fails if the molecule is what the subject is grown on, cultured on, or fed. "
    "(3) DIRECTION — fails if the sentence states the reverse relation. (4) EXACT ENTITY — the "
    "relation must be asserted of THIS subject and THIS target, not of a broader class containing "
    "one of them and not of a sibling in a list; but if the sentence's own subject IS the class and "
    "the class is what is being asked about, this check PASSES. (5) NO INDIRECT CHAIN — fails if the "
    "subject reaches the target only through an intermediate. (6) NEGATION AND CONTRAST — fails if "
    "the sentence denies the relation, or asserts it of a different subject the named entity is only "
    "contrasted against. (7) ENUMERATION — fails if the target appears only as an example from an "
    "open class ('such as', 'e.g.'), or only inside a Methods formula, variable definition, or "
    "figure legend; a CLOSED list of reported findings PASSES. (8) STUDY ROLE — fails if the entity "
    "appears only as a control, comparator, reagent, assay tool, or stimulus. (9) EXPRESSION vs "
    "ACTIVITY — for binding/activation, fails if the sentence reports a change in the TARGET'S OWN "
    "expression or abundance rather than the subject acting on it, unless the lane's admissible "
    "relation IS inducing the target's production."
)
_PASS1_CHECK_VARIANTS = {"blunt": _PASS1_CHECKS_BLUNT, "long": _PASS1_CHECKS_LONG}


#
#   Change one half at a time, or measure both halves separately.
#
# A prompt edit that simultaneously ADDS recall (new phrasings to accept) and ADDS precision (new
# classes to reject) cannot attribute its own outcome. The aggregate metric moves, and there is no
# way to tell which half moved it — or whether one half helped while the other hurt.
#
# The case this comes from. `_LENIENT_V2` below bundled both. Measured A/B on 405 human-expert gold
# rows: false-drop 25.1% -> 28.4%, F1 77.1% -> 77.0%. Read at the aggregate it looks like a null
# result and the natural conclusion is "the revision did nothing". The TP/FP split says otherwise:
#   FP 47 -> 35  (the EXCLUSIONS worked — 12 fewer false accepts)
#   TP 182 -> 174 (the ADDITIONS did not fire — 8 fewer true accepts)
# One half was a genuine improvement and the other was a regression, and only decomposing the
# confusion matrix revealed it. Had the halves shipped separately, the exclusions would have been
# adopted and the additions discarded; bundled, both were discarded together.
#
# How to apply: ship the halves as separate flags and A/B each against the same frozen evaluation
# set, OR ship them together but ALWAYS report TP/FP/FN/TN — never F1 or accuracy alone. A single
# aggregate number is not a measurement of a two-part change.

# ── pass-1 lenient clause, two versions ──────────────────────────────────────────────────────
# V1 is the shipped clause (the F1 0.790 baseline configuration). V2 was written against a Measured
# error census, not intuition: the 61 gold-TRUE rows `gpt-oss-120b` rejected were classified blind by
# three independent weight families (mistral / zhipu / moonshot, none sharing gpt-oss's lineage), and
# the majority verdicts were:
#     RESISTANCE_OR_SUSCEPTIBILITY 24.6% · CORRELATION_ONLY 21.3% · DIRECTION_REVERSED 13.1% ·
#     LIST_MEMBERSHIP 9.8% · MODEL_SYSTEM_OR_MARKER 4.9% · TIED 9.8% · STATED_DIRECT only 14.8%
# So ~85% of the "false drops" are the gate WORKING and the gold label being more generous than the
# ontology — resistance phenotypes are explicitly INADMISSIBLE, and a
# correlation is not a mechanism. Only the 14.8% are genuine misses.
#
# V2 therefore does TWO things, and the second is the reason it can be considered at all:
#   (1) RECALL — it names the three phrasings the genuine misses actually used: stated metabolic
#       CAPABILITY ("which is able to ferment X", "capable of producing Y from X"), the SUBSTRATE
#       side ("assimilating X", "produces Y from X" — the organism acts on X too), and indirect
#       production ("leading to the formation of Y").
#   (2) PRECISION — it explicitly names the four classes that produced 85% of the drops and tells the
#       model those are NOT relationships. A recall-only edit to a pass-1 prompt is trivially
#       "better" on recall and is exactly how a provenance-gated graph fills with non-mechanism;
#       pairing the additions with the exclusions is what makes the change testable in both
#       directions rather than a one-way ratchet.
# Default OFF (`EVIDENCE_GRAPH_PASS1_LENIENT_V2`) until the gold census shows recall up AND precision flat.
_LENIENT_V1 = (
    " A relationship counts as stated if the sentence expresses it directly OR through "
    "standard biomedical phrasing — e.g. 'Y, the receptor of X' / 'receptor for X' (X binds "
    "or activates Y), 'Y in an X-dependent manner' (X drives Y), or 'X-derived Y' / 'Y from "
    "X' (X produces Y). Choose 'none' only when the sentence expresses no such relationship "
    "and the entities merely co-occur."
)
_LENIENT_V2 = _LENIENT_V1 + (
    " A stated CAPABILITY also counts — 'X, which ferments/metabolizes/degrades/assimilates Y', "
    "'X is able to / capable of producing Y', and 'X produces Z from Y' (there X acts on Y as the "
    "substrate). So does an explicitly stated production chain — 'X..., leading to the formation "
    "of Y'."
    " But do NOT choose a relationship label for any of the following, which are not relationships "
    "between these two entities: (a) a CORRELATION or abundance association ('X correlated with Y', "
    "'X was associated with levels of Y', 'X tracked Y'); (b) RESISTANCE, susceptibility or "
    "sensitivity of an organism to a compound; (c) either entity merely APPEARING IN A LIST, gene "
    "enumeration, GO-term dump or table fragment; (d) a relation stated in the REVERSE direction "
    "(Y acts on X); (e) an entity named only as an experimental model, knockout, or biomarker "
    "readout. For all of those, answer 'none'."
)


def build_prompt(
    pair: CandidatePair, *, lenient: bool = False, checks: str = "off",
    lenient_v2: bool | None = None,
) -> tuple[str, str]:
    """Parameterized MINERVA-style prompt for the pair-type — verbatim sentence,
    letter-coded label menu, explicit no-background-knowledge precision guard.

    ``checks`` selects a PASS-1 discriminator variant ("off" = shipped behavior, unchanged;
    "blunt" / "long" per `_PASS1_CHECK_VARIANTS`). It is mutually exclusive with ``lenient``:
    the lenient clause is the leak these variants exist to close, so passing both is a caller
    error rather than a silently-resolved precedence.

    ``lenient_v2`` selects the v2 lenient clause (measured-error-census revision; see the module
    constants). ``None`` = resolve ``EVIDENCE_GRAPH_PASS1_LENIENT_V2`` at call time."""
    if lenient_v2 is None:   # resolved at CALL time via resolve_flag, never read off os.environ
        from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag
        lenient_v2 = resolve_flag("EVIDENCE_GRAPH_PASS1_LENIENT_V2",
                                  bool(FLAG_DEFAULTS["EVIDENCE_GRAPH_PASS1_LENIENT_V2"]))
    config = PAIR_CONFIG[(pair.src_class, pair.dst_class)]
    s, o = pair.src_name, pair.dst_name
    menu = "\n".join(
        f"{letter}) {word}: {gloss.format(s=s, o=o)}."
        for (letter, _et, word, gloss) in config.options
    )
    letters = ", ".join(opt[0] for opt in config.options)
    system = (
        "You are an expert in microbiome-host molecular signaling. Given an excerpt from a "
        f"research paper, identify the relationship between a {config.subject_role} and a "
        f"{config.object_role}. Be faithful only to the sentence; do not use outside knowledge. "
        "Answer with a single label letter."
    )
    user = (
        "Label definitions:\n"
        f"{menu}\n\n"
        "Use the 'none' label if the relationship is not stated in this sentence; rely only on "
        "the sentence, not background knowledge.\n\n"
        f"Evidence: {pair.sentence}\n\n"
        f"What is the relationship between the {config.subject_role} '{s}' and the "
        f"{config.object_role} '{o}'? Answer with a single letter ({letters})."
    )
    if lenient and checks != "off":
        raise ValueError(
            f"build_prompt: lenient=True is mutually exclusive with checks={checks!r} — the lenient "
            "clause is the leak the discriminator variants exist to close."
        )
    if lenient:
        user += _LENIENT_V2 if lenient_v2 else _LENIENT_V1
    elif checks != "off":
        try:
            body = _PASS1_CHECK_VARIANTS[checks]
        except KeyError:
            raise ValueError(
                f"build_prompt: unknown checks={checks!r}; expected 'off' or one of "
                f"{sorted(_PASS1_CHECK_VARIANTS)}"
            ) from None
        user += body.format(none=_none_letter(config))
    return system, user


def parse_spine_label(text: str, *, src_class: NodeClass, dst_class: NodeClass) -> str:
    """Robust single-letter parse, fail-closed to the NONE letter (precision-first:
    an unreadable answer must never become an edge). Letter token first, then a
    predicate-word fallback."""
    config = PAIR_CONFIG[(src_class, dst_class)]
    letters = [opt[0] for opt in config.options]
    word_to_letter = {opt[2].lower(): opt[0] for opt in config.options}

    normalized = _strip_think(text or "").lower()
    if not normalized:
        return _none_letter(config)
    first_line = normalized.splitlines()[0]
    tokens = [t.strip("()[]{}:;,.\"'`* ") for t in first_line.split()]
    for tok in tokens:
        if tok in letters:
            return tok
    for word, letter in word_to_letter.items():
        if word in normalized:
            return letter
    return _none_letter(config)


def _predicate_word(pair: CandidatePair, edge_type: EdgeType) -> str:
    """The predicate verb for an edge type within its pair-type (e.g. PRODUCES->'produces')."""
    config = PAIR_CONFIG[(pair.src_class, pair.dst_class)]
    return next(word for (_letter, et, word, _gloss) in config.options if et == edge_type)


# Faithfulness-CLAIM phrasing overrides per edge type. Default = the predicate word, which reads
# correctly for most edges ("X produces Y", "X activates Y"). CONVERTS is special: its dst is the
# PRODUCT (the microbe converts a SUBSTRATE into dst), so the bare "X converts {dst}" mis-frames
# dst as the substrate and trips the substrate-vs-product discriminator on TRUE conversions
# (Tier-3 dropped Clostridium->secondary-bile-acid 0/3). Framing dst explicitly as the
# product ("converts a substrate into {dst}") restores the discriminator's intended behavior.
_CLAIM_PHRASING: dict = {
    EdgeType.CONVERTS: "converts a substrate into",
}


def _entailment_claim_text(pair: CandidatePair, edge_type: EdgeType) -> str:
    """The CLAIM string the faithfulness gate checks. Uses an explicit per-edge-type phrasing when
    the bare predicate would misframe the object (CONVERTS), else '{src} {predicate} {dst}'."""
    predicate = _CLAIM_PHRASING.get(edge_type) or _predicate_word(pair, edge_type)
    return f"{pair.src_name} {predicate} {pair.dst_name}"


# Explicit faithfulness discriminators (precision pass, Step 4/A). These name the 6 FP
# biomedical phrasing". A passive-OK preamble preserves recall on canonical edges (nominalized
# 'production of X', 'X-producing', 'X-dependent manner'). Appended to BOTH the strict and
# lenient faithfulness prompts. NOTE: efficacy is measured on a gold subset before the
# mechanistic-lane gate is enabled — these are instructions, not a guarantee the model obeys.
_ENTAILMENT_DISCRIMINATORS = (
    " A relation IS stated when expressed directly OR through standard passive/nominalized "
    "phrasing ('production of X', 'X-producing', 'X-derived', 'in an X-dependent manner', "
    "'the receptor of X'). Beyond that, answer NOT_ENTAILED if ANY of these checks fails: "
    "(1) SUBJECT/AGENT — the named subject must be the entity that performs the relation; "
    "NOT_ENTAILED if a different entity (the host, another organism, or a cross-feeding "
    "partner) performs it, or the subject is only acted upon. "
    "(2) SUBSTRATE vs PRODUCT — NOT_ENTAILED if the molecule is something the subject is "
    "grown on, cultured on, or fed (a substrate), not something it makes/converts. "
    "(3) DIRECTION — NOT_ENTAILED if the sentence states the reverse relation (the target "
    "drives the subject, or 'X is mediated by Y' when the claim is 'X acts on Y'). "
    "(4) NAMED TARGET — for binding/activation, NOT_ENTAILED unless THIS exact target is the "
    "one named; watch 'A and B... X and Y, respectively' list mappings. "
    "(5) NO INDIRECT CHAIN — NOT_ENTAILED if the subject acts only via an intermediate "
    "('X is metabolized into Z, which binds Y' does not entail 'X binds Y'). "
    "(6) NEGATION — NOT_ENTAILED if the sentence negates or denies the relation "
    "('without', 'did not', 'fails to', 'no... activation')."
)


def build_entailment_prompt(
    pair: CandidatePair, edge_type: EdgeType, *, lenient: bool = False
) -> tuple[str, str]:
    """Faithfulness check: does the verbatim sentence DIRECTLY STATE the claim, or do the
    two entities merely co-occur? Refutation-framed (default NOT_ENTAILED) — this is the
    semantic gate the classification vote lacks (self-agreement, even at N samples, is not
    entailment; at the locked 1 sample there is no agreement signal at all).
    ``lenient`` accepts indirect-but-stated biomedical phrasings ('the receptor of',
    'X-dependent', 'from X') while still rejecting background-knowledge / co-occurrence."""
    claim = _entailment_claim_text(pair, edge_type)
    if lenient:
        system = (
            "You are a careful fact-checker for biomedical relation extraction. You are given one "
            "sentence and a CLAIM. Answer ENTAILED if the sentence states the relationship directly "
            "OR expresses it through standard biomedical phrasing (e.g. 'the receptor of', 'in an "
            "X-dependent manner', 'X-derived', 'from X'). Answer NOT_ENTAILED only if the sentence "
            "does not express the relationship at all — the entities merely co-occur, appear in a "
            "list, or the link comes from outside knowledge. Use only the sentence."
        )
    else:
        system = (
            "You are a strict fact-checker for biomedical relation extraction. You are given one "
            "sentence from a paper and a CLAIM. Decide whether the sentence DIRECTLY STATES the claim. "
            "Answer ENTAILED only if the sentence asserts that relationship. Answer NOT_ENTAILED if the "
            "two entities merely co-occur, appear together in a list, are only compared or correlated, "
            "or the relationship is not explicitly stated. When in doubt, answer NOT_ENTAILED. Use only "
            "the sentence, not outside knowledge."
        )
    user = (
        f"Sentence: {pair.sentence}\n\n"
        f"Claim: {claim}.\n\n"
        "Does the sentence directly state this claim? Answer ENTAILED or NOT_ENTAILED."
        + _ENTAILMENT_DISCRIMINATORS
    )
    return system, user


def parse_entailment(text: str) -> bool:
    """Fail-closed parse: True only on a clear ENTAILED/yes; NOT_ENTAILED, negatives, and
    anything unreadable -> False (a co-occurrence must never survive as an edge)."""
    t = _strip_think(text or "").lower()
    if not t:
        return False
    if "not_entailed" in t or "not entailed" in t or t.split()[0] in {"no", "not", "false"}:
        return False
    if "entailed" in t or t.split()[0] in {"yes", "true"}:
        return True
    return False


def verify_entailment(
    backend, pair: CandidatePair, edge_type: EdgeType, *,
    temperatures: Optional[list] = None, max_new_tokens: int = 256, lenient: bool = False,
) -> tuple[bool, dict]:
    """Sample the faithfulness check; require UNANIMOUS ENTAILED (precision-first).
    Returns (entailed, votes).

    ``max_new_tokens`` must leave room for a reasoning model's thinking budget: a Gemini
    thinking model at reasoning_effort=low spends ~40-50 hidden tokens before the 2-token
    ENTAILED/NOT_ENTAILED answer, so a tiny budget (the old default of 8) returns EMPTY
    content (finish_reason=length) and the gate fails closed on every pair — silently
    killing recall. 256 gives ample headroom; billing is on the ~110 tokens actually used,
    and a non-thinking model (medgemma) still stops right after the short answer."""
    temps = temperatures if temperatures is not None else ENTAILMENT_TEMPS
    system, user = build_entailment_prompt(pair, edge_type, lenient=lenient)
    results = [parse_entailment(backend.sample(
        system=system, user=user, temperature=t, max_new_tokens=max_new_tokens)) for t in temps]
    yes = sum(results)
    return (yes == len(results)), {"entailed": yes, "not_entailed": len(results) - yes}


def classify_pair(
    backend, pair: CandidatePair, *, temperatures: list[float], max_new_tokens: int = 16,
    lenient: bool = False, checks: str = "off", lenient_v2: bool | None = None,
) -> PairVerdict:
    """N-sample self-consistency on the verbatim sentence (N = len(temperatures)). ACCEPT only
    on a unanimous non-NONE vote; split -> REVIEW; unanimous NONE -> REJECT. NOTE: the locked
    production teacher passes a SINGLE temperature, so N=1 and the unanimity test is a no-op
    (one vote always "wins unanimously") — production precision is carried by the deterministic
    gates + grounding + the scoped entailment gate, not by vote agreement (see module docstring)."""
    system, user = build_prompt(pair, lenient=lenient, checks=checks, lenient_v2=lenient_v2)
    label_map = {opt[0]: opt[1] for opt in PAIR_CONFIG[(pair.src_class, pair.dst_class)].options}

    labels: list[str] = []
    for temperature in temperatures:
        raw = backend.sample(system=system, user=user, temperature=temperature, max_new_tokens=max_new_tokens)
        labels.append(parse_spine_label(raw, src_class=pair.src_class, dst_class=pair.dst_class))

    vote = Counter(labels)
    top_label, top_count = vote.most_common(1)[0]
    unanimous = top_count == len(labels)
    votes = {k: int(v) for k, v in vote.items()}

    if not unanimous:
        return PairVerdict(REVIEW, None, labels, votes, False)
    edge_type = label_map.get(top_label)
    if edge_type is None:
        return PairVerdict(REJECT, None, labels, votes, True)
    return PairVerdict(ACCEPT, edge_type, labels, votes, True)


def extract_edges(
    backend, pairs: list[CandidatePair], *, temperatures: list[float], max_new_tokens: int = 16,
    entailment: bool = False, entailment_temperatures: Optional[list] = None,
    entailment_lanes: Optional[frozenset] = None, lenient: bool = False,
    domain_gate: bool = True, entailment_edge_types: Optional[frozenset] = None,
    cue_gate: bool = False, specificity_gate: bool = False,
) -> ExtractResult:
    """Classify every candidate; assemble ACCEPTs through ``emit_edge`` (grammar +
    provenance gate); log REVIEW/REJECT without emitting. When ``entailment`` is set, an
    ACCEPT additionally passes the faithfulness gate (``verify_entailment``) — a sentence
    that only co-occurs the entities is downgraded to ENTAIL_REJECT and no edge is written.
    ``entailment_lanes`` restricts the gate to pairs whose ``dst_class`` is in the set
    (None = all lanes; the runner passes ``ENTAILMENT_LANES`` = Outcome-only).

    ``domain_gate`` (default ON) runs the deterministic pre-LLM domain-relevance gate: a
    candidate whose sentence is off-domain (engineered/environmental/plant/food) is routed
    to ``off_domain`` and emits no edge — and the LLM is NOT sampled for it (cost saving).

    ``backend`` is either a ``RelationBackends(proposer=..., verifier=...)`` pair — the production
    contract, whose construction has already PROVEN the two are different model families — or a bare
    backend. A bare REAL backend with ``entailment=True`` is self-verification and RAISES here, before
    any token is spent (see ``require_independent_verifier``)."""
    if entailment:
        require_independent_verifier(backend, context="extract_edges faithfulness gate")
    proposer, verifier = _proposer(backend), _verifier(backend)

    edges: list[SpineEdge] = []
    reviews: list[tuple[CandidatePair, PairVerdict]] = []
    rejects: list[tuple[CandidatePair, PairVerdict]] = []
    verdicts: list[tuple[CandidatePair, PairVerdict]] = []
    off_domain: list = []

    for pair in pairs:
        if domain_gate:
            reason = _pair_off_domain_reason([pair.sentence])
            if reason is not None:
                v = PairVerdict(OFF_DOMAIN, None, [f"off_domain={reason}"], {}, False)
                verdicts.append((pair, v))
                off_domain.append((pair, v))
                continue
        verdict = classify_pair(proposer, pair, temperatures=temperatures,
                                max_new_tokens=max_new_tokens, lenient=lenient)
        if verdict.verdict == ACCEPT and verdict.edge_type is not None:
            if _entailment_applies(pair, entailment, entailment_lanes,
                                   edge_type=verdict.edge_type,
                                   entailment_edge_types=entailment_edge_types):
                # VERIFIER, not the proposer: the model that checks the claim must not be the model
                # that made it (proposer != verifier, enforced by RelationBackends construction).
                entailed, ev = verify_entailment(
                    verifier, pair, _entailment_claim_type(verdict.edge_type),
                    temperatures=entailment_temperatures, lenient=lenient)
                if not entailed:
                    verdict = PairVerdict(ENTAIL_REJECT, verdict.edge_type,
                                          verdict.labels + [f"entailment={ev['entailed']}/{sum(ev.values())}"],
                                          verdict.votes, verdict.unanimous)
                    verdicts.append((pair, verdict))
                    rejects.append((pair, verdict))
                    continue
            # Deterministic faithfulness cue-gate ($0; default OFF in the library). Drop an accept
            # whose sentence carries an FP signature (substrate/hedge/mechanistic-association);
            # recall-safe (cues fire on 0 true edges, pilot-counted).
            if cue_gate:
                cue = faithfulness_cue_reason(pair.sentence, verdict.edge_type)
                if cue:
                    verdict = PairVerdict(CUE_REJECT, verdict.edge_type,
                                          verdict.labels + [f"cue={cue}"], verdict.votes,
                                          verdict.unanimous)
                    verdicts.append((pair, verdict))
                    rejects.append((pair, verdict))
                    continue
            # Deterministic emit gates (resistance / receptor name-drop), ALWAYS on, lane-scoped.
            # Single source of truth: emit_gate_reason() — shared with the other extract paths AND the
            # Gemini-batch collector, so a gate can never be wired into one emit path and forgotten in
            # another (the drift). Runs on this sentence (the provenance that would be written).
            g = emit_gate_reason(pair.src_class, pair.dst_class, pair.sentence)
            if g:
                vc, reason = g
                verdict = PairVerdict(vc, verdict.edge_type,
                                      verdict.labels + [reason], verdict.votes, verdict.unanimous)
                verdicts.append((pair, verdict))
                rejects.append((pair, verdict))
                continue
            verdicts.append((pair, verdict))
            _edge, _spec = emit_edge_specificity_gated(
                specificity_gate=specificity_gate,
                src_id=pair.src_name, src_class=pair.src_class, src_name=pair.src_name,
                edge_type=verdict.edge_type,
                dst_id=pair.dst_name, dst_class=pair.dst_class, dst_name=pair.dst_name,
                pmid=pair.pmid, sentence=pair.sentence,
                src_grounding=pair.src_grounding, dst_grounding=pair.dst_grounding,
            )
            if _spec:                       # specificity_gate ON -> audit-route (never to served edges)
                rejects.append((pair, verdict))
            else:
                edges.append(_edge)
        elif verdict.verdict == REVIEW:
            verdicts.append((pair, verdict))
            reviews.append((pair, verdict))
        else:
            verdicts.append((pair, verdict))
            rejects.append((pair, verdict))

    # AUDIT-ONLY demotion: partition out accepted edges whose lane is audit-only (capability != trust).
    audit_only = [e for e in edges if is_audit_only(e.src.node_class, e.dst.node_class)]
    edges = [e for e in edges if not is_audit_only(e.src.node_class, e.dst.node_class)]
    return ExtractResult(edges=edges, reviews=reviews, rejects=rejects, verdicts=verdicts,
                         off_domain=off_domain, audit_only=audit_only)


# Design B — distinct-pair single-call relation classification.
#
# Problem (cost + double-count): the per-sentence flow above classifies a
# (src,dst) pair once PER sentence it co-occurs in, so a pair recurring across N
# sentences costs N calls (the 94k cost driver), and the sliding-window chunker's
# overlap classifies an overlap sentence's pairs twice (double-pay + inflated
# support). Each per-sentence call is sentence-conditioned; current graph recall
# is the OR over a pair's sentences (an edge if ANY sentence states it).
#
# Design B classifies each DISTINCT (pmid, src_class, src, dst_class, dst) pair
# ONCE, in a single call that receives ALL the pair's candidate sentences and
# returns the edge type + WHICH sentence states it. The OR-over-sentences moves
# INSIDE the one call -> recall-neutral by design, the double-pay removed. The
# cited sentence becomes the edge's provenance; every candidate sentence already
# contains both entities (``build_candidate_pairs`` only pairs spans co-occurring
# in the same sentence), so ANY cited sentence is valid provenance. No entailment
# in this path — the locked teacher is no-entailment.


@dataclass(frozen=True)
class PairEvidence:
    """A distinct (pmid, src, dst) pair plus ALL the candidate sentences it occurs
    in. The single-call unit for Design B; ``sentences`` is dedup'd by exact string
    (which removes the chunk-overlap double-count) with first-seen order preserved.
    Grounding carries the first non-None CURIE per side (same MERGE-key contract as
    ``CandidatePair``)."""

    pmid: str
    src_class: NodeClass
    src_name: str
    dst_class: NodeClass
    dst_name: str
    src_grounding: Optional[str] = None
    dst_grounding: Optional[str] = None
    sentences: tuple[str, ...] = ()


_ENZYME_SOURCE_FENCE_ARMS: frozenset = frozenset({EdgeType.INHIBITS, EdgeType.ACTIVATES, EdgeType.MODULATES})


def apply_microbe_source_fence(edges: list) -> list:
    """I2 microbe-derived-source fence (graph-assembly, applied on the FULL edge set).

    A `Metabolite-[INHIBITS|ACTIVATES|MODULATES]->Enzyme` edge is kept ONLY IF its subject metabolite
    traces to a microbial producer — i.e. it is the object of a `Microbe-[PRODUCES|CONVERTS]->Metabolite`
    edge in the same set (matched by grounding CURIE, falling back to node_id). A HOST/dietary metabolite
    inhibiting a host enzyme (e.g. glucose -| hexokinase) is generic Reactome/BRENDA feedback biology,
    NOT the microbe->host interface, so it is dropped. This keeps the I2 host-enzyme arm microbe-specific
    (the adversary's dilution guard). All other edge types pass through unchanged. Idempotent; order-preserving.
"""
    def _ident(node) -> str:
        return node.grounding or node.node_id

    microbe_produced = {
        _ident(e.dst)
        for e in edges
        if e.src.node_class == NodeClass.MICROBE
        and e.dst.node_class == NodeClass.METABOLITE
        and e.edge_type in (EdgeType.PRODUCES, EdgeType.CONVERTS)
    }
    kept = []
    for e in edges:
        if (e.src.node_class == NodeClass.METABOLITE
                and e.dst.node_class == NodeClass.ENZYME
                and e.edge_type in _ENZYME_SOURCE_FENCE_ARMS
                and _ident(e.src) not in microbe_produced):
            continue  # host/dietary metabolite -> host enzyme = generic feedback biology, drop
        kept.append(e)
    return kept


def apply_microbe_source_fence_dicts(edges: list) -> list:
    """Dict-schema adapter for :func:`apply_microbe_source_fence`.

    ``scripts/neo4j_load_spine.py`` reads FLAT edge dicts (``{src, src_class, edge_type, dst,
    dst_class, src_grounding, dst_grounding, ...}``), not ``SpineEdge`` objects, so the I2 fence
    has to run on that shape at load time. Same semantics as the object fence: a
    ``Metabolite-[INHIBITS|ACTIVATES|MODULATES]->Enzyme`` dict is kept ONLY IF its subject
    metabolite is the object of a ``Microbe-[PRODUCES|CONVERTS]->Metabolite`` dict in the same set.
    Identity matches the loader's own ``src_id`` derivation (``src_grounding`` else the display
    name ``src``). Order-preserving, idempotent; all other edge types pass through unchanged."""
    arms = {a.value for a in _ENZYME_SOURCE_FENCE_ARMS}
    produce = {EdgeType.PRODUCES.value, EdgeType.CONVERTS.value}

    def _ident(e: dict, side: str) -> str:
        return e.get(f"{side}_grounding") or e.get(side)

    microbe_produced = {
        _ident(e, "dst")
        for e in edges
        if e.get("src_class") == NodeClass.MICROBE.value
        and e.get("dst_class") == NodeClass.METABOLITE.value
        and e.get("edge_type") in produce
    }
    kept = []
    for e in edges:
        if (e.get("src_class") == NodeClass.METABOLITE.value
                and e.get("dst_class") == NodeClass.ENZYME.value
                and e.get("edge_type") in arms
                and _ident(e, "src") not in microbe_produced):
            continue  # host/dietary metabolite -> host enzyme = generic feedback biology, drop
        kept.append(e)
    return kept


def group_pairs_by_distinct(
    per_sentence_spans: list[list[SpineEntitySpan]], sentences: list[str], *, pmid: str,
    provenance_scope: Optional[str] = None, max_pair_tokens: Optional[int] = None,
    attribution_prefilter: Optional[bool] = None, abbrev_prefilter: Optional[bool] = None,
    adjacent_head_guard: Optional[bool] = None,
) -> list[PairEvidence]:
    """Collapse a paper's per-sentence candidate pairs into one ``PairEvidence`` per
    DISTINCT (src_class, src_name, dst_class, dst_name).

    Reuses ``build_candidate_pairs`` per sentence (so the spine grammar + direction
    are identical to the per-sentence path), then groups the resulting pairs by the
    4-tuple key. For each group it collects the distinct stating sentences (dedup by
    exact string — the chunk-overlap fix — first-seen order preserved) and the first
    non-None grounding per side. Returns one ``PairEvidence`` per distinct pair, in
    first-seen order. ``provenance_scope``/``max_pair_tokens`` thread the T2 clause-scope
    knob down so the deployed path inherits the same offset-aware provenance binding.

    ``attribution_prefilter`` (T3, default None -> env ``EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER``,
    default OFF) diverts SECONDARY (attributed-restatement) sentences to audit-only BEFORE
    pairing, so both extraction builders inherit the citation-attribution gate from this one
    source. Recall-safe: only SECONDARY is dropped; PRIMARY/CITED_PROXY pass through.
"""
    from src.citation_attribution import attribution_prefilter_enabled, divert_attributed_spans
    if attribution_prefilter_enabled(attribution_prefilter):
        per_sentence_spans, _diverted = divert_attributed_spans(
            sentences, per_sentence_spans, enabled=True)

    # DOCUMENT-SCOPE abbreviation prefilter (wired 2026-08-04). Placed HERE, beside the attribution
    # divert, because this is the one chokepoint all three extraction entry points already share
    # (run_stage_a_pairs, run_spine_batch, run_spine_overnight) — wiring it at a single entry point
    # instead would have reproduced the declared-not-wired defect it exists to close.
    # Ordering note: it runs AFTER the attribution divert deliberately. A SECONDARY sentence is
    # already out of scope, so resolving its abbreviations would spend Schwartz-Hearst work on spans
    # nothing will read; the definition SET is document-wide either way, so no definition is lost.
    from src.abbrev_resolver import abbrev_prefilter_enabled, divert_abbrev_mismatch_spans
    if abbrev_prefilter_enabled(abbrev_prefilter):
        per_sentence_spans, _abbrev_dropped = divert_abbrev_mismatch_spans(
            sentences, per_sentence_spans, enabled=True)
        # §3 Principle 1: drops are experimental data. They are pushed to the module-level sink
        # rather than returned, because the historical defect here was a caller assigning the
        # diverted list to `_diverted` and throwing it away — a sink the producer owns cannot be
        # discarded by a caller that forgets to drain it.
        if _abbrev_dropped:
            from src.abbrev_resolver import record_abbrev_drops
            record_abbrev_drops(pmid, _abbrev_dropped)

    # ADJACENT-HEAD-NOUN guard (wired 2026-08-06). Same chokepoint as the two above, for the same
    # reason: wiring at an entry point instead would reproduce the declared-not-wired defect.
    # Ordering: LAST of the three. The other two remove whole sentences / mis-defined acronyms; this
    # one inspects the token after a span, which is only meaningful on spans that survived them.
    # It is the deterministic half of the external-expert repair — the contextual validator was
    # measured first and caught 2 of the 31 surviving errors
    # (an internal audit artifact), so these classes cannot be left
    # to the LLM tier the way TIER-2 bindings are.
    from src.adjacent_head_guard import divert_adjacent_head_spans, guard_enabled
    if guard_enabled(adjacent_head_guard):
        per_sentence_spans, _head_dropped = divert_adjacent_head_spans(
            sentences, per_sentence_spans, enabled=True)
        if _head_dropped:
            from src.adjacent_head_guard import record_drops
            record_drops(pmid, _head_dropped)

    order: list[tuple] = []
    sents_by_key: dict[tuple, list[str]] = {}
    seen_sent: dict[tuple, set[str]] = {}
    src_g: dict[tuple, Optional[str]] = {}
    dst_g: dict[tuple, Optional[str]] = {}

    for spans, sentence in zip(per_sentence_spans, sentences):
        for cp in build_candidate_pairs(spans, sentence=sentence, pmid=pmid,
                                        provenance_scope=provenance_scope,
                                        max_pair_tokens=max_pair_tokens):
            key = (cp.src_class, cp.src_name, cp.dst_class, cp.dst_name)
            if key not in sents_by_key:
                order.append(key)
                sents_by_key[key] = []
                seen_sent[key] = set()
                src_g[key] = None
                dst_g[key] = None
            if cp.sentence not in seen_sent[key]:
                seen_sent[key].add(cp.sentence)
                sents_by_key[key].append(cp.sentence)
            if src_g[key] is None and cp.src_grounding is not None:
                src_g[key] = cp.src_grounding
            if dst_g[key] is None and cp.dst_grounding is not None:
                dst_g[key] = cp.dst_grounding

    out: list[PairEvidence] = []
    for key in order:
        src_class, src_name, dst_class, dst_name = key
        out.append(PairEvidence(
            pmid=pmid, src_class=src_class, src_name=src_name,
            dst_class=dst_class, dst_name=dst_name,
            src_grounding=src_g[key], dst_grounding=dst_g[key],
            sentences=tuple(sents_by_key[key]),
        ))
    return out


def pair_to_dict(pe: "PairEvidence") -> dict:
    """Serialize a PairEvidence to a JSON-safe dict — the Stage A -> pairs.jsonl format
. NodeClass -> its string value; sentences tuple -> list."""
    from src.grounding_specificity import taxon_rank  # noqa: PLC0415 (local: avoid import cycle)
    d = {
        "pmid": pe.pmid,
        "src_class": pe.src_class.value, "src_name": pe.src_name,
        "dst_class": pe.dst_class.value, "dst_name": pe.dst_name,
        "src_grounding": pe.src_grounding, "dst_grounding": pe.dst_grounding,
        "sentences": list(pe.sentences),
    }
    # Rank TAG (roll-up sub-layer): a high-rank taxon endpoint carries its NCBI rank so the serve layer
    # can filter/roll-up. Only emitted for above-genus taxa (specific taxa + non-taxa carry no tag).
    for side in ("src", "dst"):
        rank = taxon_rank(getattr(pe, f"{side}_grounding"))
        if rank:
            d[f"{side}_taxon_rank"] = rank
    return d


def pair_from_dict(d: dict) -> "PairEvidence":
    """Inverse of ``pair_to_dict`` — reconstruct a PairEvidence from a pairs.jsonl row so Stage B
    (run_spine_batch --pairs-file) skips NER yet builds byte-identical request keys."""
    return PairEvidence(
        pmid=d["pmid"],
        src_class=NodeClass(d["src_class"]), src_name=d["src_name"],
        dst_class=NodeClass(d["dst_class"]), dst_name=d["dst_name"],
        src_grounding=d.get("src_grounding"), dst_grounding=d.get("dst_grounding"),
        sentences=tuple(d.get("sentences", ())),
    )


def build_prompt_multi(pair: PairEvidence, *, lenient: bool = False) -> tuple[str, str]:
    """Multi-sentence variant of ``build_prompt``: the SAME label menu for the
    (src_class, dst_class) pair-type, but the evidence is a NUMBERED list of all the
    pair's candidate sentences, and the model is asked for the label letter AND the
    number of the sentence that states it (the none-letter if none state it). The
    no-outside-knowledge precision guard and the optional lenient clause are reused
    verbatim from ``build_prompt``."""
    config = PAIR_CONFIG[(pair.src_class, pair.dst_class)]
    s, o = pair.src_name, pair.dst_name
    menu = "\n".join(
        f"{letter}) {word}: {gloss.format(s=s, o=o)}."
        for (letter, _et, word, gloss) in config.options
    )
    letters = ", ".join(opt[0] for opt in config.options)
    none_letter = _none_letter(config)
    numbered = "\n".join(f"[{i}] {sent}" for i, sent in enumerate(pair.sentences, 1))
    system = (
        "You are an expert in microbiome-host molecular signaling. Given several excerpts from "
        f"research papers, identify the relationship between a {config.subject_role} and a "
        f"{config.object_role}. Be faithful only to the sentences; do not use outside knowledge. "
        "Answer with a single label letter and the number of the sentence that states it."
    )
    user = (
        "Label definitions:\n"
        f"{menu}\n\n"
        "Use the 'none' label if the relationship is not stated in ANY sentence; rely only on "
        "the sentences, not background knowledge.\n\n"
        "Numbered sentences:\n"
        f"{numbered}\n\n"
        f"What is the relationship between the {config.subject_role} '{s}' and the "
        f"{config.object_role} '{o}'? Answer with a single label letter ({letters}) AND the "
        f"number of the one sentence that states it (e.g. 'a 2'). If no sentence states the "
        f"relationship, answer '{none_letter}'."
    )
    if lenient:
        user += (
            " A relationship counts as stated if a sentence expresses it directly OR through "
            "standard biomedical phrasing — e.g. 'Y, the receptor of X' / 'receptor for X' (X binds "
            "or activates Y), 'Y in an X-dependent manner' (X drives Y), or 'X-derived Y' / 'Y from "
            "X' (X produces Y). Choose 'none' only when no sentence expresses such a relationship "
            "and the entities merely co-occur."
        )
    return system, user


def parse_multi(
    text: str, *, src_class: NodeClass, dst_class: NodeClass
) -> tuple[str, Optional[int]]:
    """Parse the multi-sentence answer into (label_letter, sentence_number_or_None).

    The letter is read exactly like ``parse_spine_label`` (letter token first, then a
    predicate-word fallback, fail-closed to the none-letter). The number is the first
    integer token in the stripped answer (None if absent). Precision-first: anything
    unreadable -> (none_letter, None), which can never become an edge."""
    config = PAIR_CONFIG[(src_class, dst_class)]
    letter = parse_spine_label(text, src_class=src_class, dst_class=dst_class)

    number: Optional[int] = None
    if letter != _none_letter(config):
        cleaned = _strip_think(text or "")
        m = re.search(r"\d+", cleaned)
        if m:
            number = int(m.group())
    return letter, number


def classify_multi(
    backend, pair: PairEvidence, *, temperatures: list[float], lenient: bool = False,
    max_new_tokens: int = 1024,
) -> tuple[PairVerdict, Optional[str]]:
    """Single-call self-consistency over ALL the pair's sentences. Samples once per
    temperature (the locked config passes a single temperature -> one call), parses
    each to (letter, number), and votes on the LETTER exactly like ``classify_pair``:
    unanimous non-none -> ACCEPT with that edge type; split -> REVIEW; unanimous none
    -> REJECT.

    On ACCEPT the cited sentence is ``pair.sentences[num-1]`` taken from the FIRST
    winning-label sample that named a valid 1-based number, else ``pair.sentences[0]``
    (always valid provenance). Returns (PairVerdict, cited_sentence_or_None)."""
    system, user = build_prompt_multi(pair, lenient=lenient)
    label_map = {opt[0]: opt[1] for opt in PAIR_CONFIG[(pair.src_class, pair.dst_class)].options}

    labels: list[str] = []
    numbers: list[Optional[int]] = []
    for temperature in temperatures:
        raw = backend.sample(system=system, user=user, temperature=temperature, max_new_tokens=max_new_tokens)
        letter, number = parse_multi(raw, src_class=pair.src_class, dst_class=pair.dst_class)
        labels.append(letter)
        numbers.append(number)

    vote = Counter(labels)
    top_label, top_count = vote.most_common(1)[0]
    unanimous = top_count == len(labels)
    votes = {k: int(v) for k, v in vote.items()}

    if not unanimous:
        return PairVerdict(REVIEW, None, labels, votes, False), None
    edge_type = label_map.get(top_label)
    if edge_type is None:
        return PairVerdict(REJECT, None, labels, votes, True), None

    # cite the sentence the winning vote named; fall back to sentences[0].
    cited = pair.sentences[0]
    for letter, number in zip(labels, numbers):
        if letter == top_label and number is not None and 1 <= number <= len(pair.sentences):
            cited = pair.sentences[number - 1]
            break
    return PairVerdict(ACCEPT, edge_type, labels, votes, True), cited


def extract_edges_multi(
    backend, pairs: list[PairEvidence], *, temperatures: list[float], lenient: bool = False,
    max_new_tokens: int = 1024, domain_gate: bool = True, specificity_gate: bool = False,
) -> ExtractResult:
    """Design-B assembly: classify each distinct ``PairEvidence`` ONCE; emit ACCEPTs
    through ``emit_edge`` (grammar + provenance gate) with the cited sentence as
    provenance and the threaded grounding CURIEs; log REVIEW/REJECT without emitting.
    No entailment in this path (the locked teacher is no-entailment). ``domain_gate``
    (default ON) routes pairs whose every sentence is off-domain to ``off_domain``, pre-LLM.

    ``verdicts`` records ``(PairEvidence, PairVerdict)`` — note these are
    ``PairEvidence``, not ``CandidatePair`` (callers that serialize verdicts read the
    shared fields: pmid, src/dst class+name, verdict, edge_type, votes).

    Accepts a ``RelationBackends`` pair as well as a bare backend; with no faithfulness gate in this
    path there is nothing to verify, so only the PROPOSER is ever sampled."""
    proposer = _proposer(backend)

    edges: list[SpineEdge] = []
    reviews: list = []
    rejects: list = []
    verdicts: list = []
    off_domain: list = []

    for pair in pairs:
        if domain_gate:
            reason = _pair_off_domain_reason(pair.sentences)
            if reason is not None:
                v = PairVerdict(OFF_DOMAIN, None, [f"off_domain={reason}"], {}, False)
                verdicts.append((pair, v))
                off_domain.append((pair, v))
                continue
        verdict, cited = classify_multi(
            proposer, pair, temperatures=temperatures, lenient=lenient, max_new_tokens=max_new_tokens)
        if verdict.verdict == ACCEPT and verdict.edge_type is not None:
            # Shared deterministic emit gates (resistance / receptor name-drop) on the CITED sentence.
            g = emit_gate_reason(pair.src_class, pair.dst_class, cited)
            if g:
                vc, reason = g
                verdict = PairVerdict(vc, verdict.edge_type,
                                      verdict.labels + [reason], verdict.votes, verdict.unanimous)
                verdicts.append((pair, verdict))
                rejects.append((pair, verdict))
                continue
            verdicts.append((pair, verdict))
            _edge, _spec = emit_edge_specificity_gated(
                specificity_gate=specificity_gate,
                src_id=pair.src_name, src_class=pair.src_class, src_name=pair.src_name,
                edge_type=verdict.edge_type,
                dst_id=pair.dst_name, dst_class=pair.dst_class, dst_name=pair.dst_name,
                pmid=pair.pmid, sentence=cited,
                src_grounding=pair.src_grounding, dst_grounding=pair.dst_grounding,
            )
            if _spec:                       # specificity_gate ON -> audit-route (never to served edges)
                rejects.append((pair, verdict))
            else:
                edges.append(_edge)
        elif verdict.verdict == REVIEW:
            verdicts.append((pair, verdict))
            reviews.append((pair, verdict))
        else:
            verdicts.append((pair, verdict))
            rejects.append((pair, verdict))

    # AUDIT-ONLY demotion: partition out accepted edges whose lane is audit-only (capability != trust).
    audit_only = [e for e in edges if is_audit_only(e.src.node_class, e.dst.node_class)]
    edges = [e for e in edges if not is_audit_only(e.src.node_class, e.dst.node_class)]
    return ExtractResult(edges=edges, reviews=reviews, rejects=rejects, verdicts=verdicts,
                         off_domain=off_domain, audit_only=audit_only)


# Option A — 2-pass composition of Design B.
#
# The 120-gold re-score showed a recall/typing trade-off WITHIN the single-call
# Design-B family: citation-mode ``classify_multi`` (letter AND citing number in
# one answer) recalled R0.917 — the citing-number burden suppresses recall —
# while letter-only (``classify_pair`` fed ALL the pair's sentences as one
# numbered block) recalled R0.972 but typed only 89% (no number => the citation
# was lost and the type signal weakened).
#
# Option A composes the two so each does the job it is best at:
#   PASS 1 (high recall): letter-only accept/reject on the numbered block via the
#     EXISTING ``classify_pair`` — recovers the R0.972 accept gate.
#   PASS 2 (typing + provenance): on ACCEPTED pairs ONLY, a focused type+cite call
#     (``classify_type_cite``) that — given the edge already exists — picks the best
#     NON-none edge-type letter and the sentence number that states it. This
#     recovers ~100% typing + an LLM-chosen cited sentence WITHOUT re-litigating the
#     accept (pass 2 can never turn an accept into a reject — it only sets the type +
#     provenance). Net: pass-1 recall is preserved, pass-2 typing/provenance added.


def build_prompt_type_cite(pair: PairEvidence, *, lenient: bool = False) -> tuple[str, str]:
    """Pass-2 prompt: the (src, dst) ARE related — pass 1 already decided that — so the
    'none' option is removed and the model picks only AMONG the real edge-types. The
    evidence is the same NUMBERED list of the pair's sentences; the answer is the best
    edge-type letter PLUS the number of the sentence that most directly states it. The
    no-outside-knowledge precision guard (and optional lenient clause) are reused."""
    config = PAIR_CONFIG[(pair.src_class, pair.dst_class)]
    s, o = pair.src_name, pair.dst_name
    non_none = [(letter, et, word, gloss) for (letter, et, word, gloss) in config.options if et is not None]
    menu = "\n".join(
        f"{letter}) {word}: {gloss.format(s=s, o=o)}."
        for (letter, _et, word, gloss) in non_none
    )
    letters = ", ".join(letter for (letter, _et, _word, _gloss) in non_none)
    numbered = "\n".join(f"[{i}] {sent}" for i, sent in enumerate(pair.sentences, 1))
    system = (
        "You are an expert in microbiome-host molecular signaling. The following "
        f"{config.subject_role} and {config.object_role} ARE related in the sentences below; "
        "your job is only to choose which kind of relationship it is and which sentence states "
        "it. Be faithful only to the sentences; do not use outside knowledge. Answer with a "
        "single label letter and the number of the sentence that states it."
    )
    user = (
        "Label definitions:\n"
        f"{menu}\n\n"
        "Numbered sentences:\n"
        f"{numbered}\n\n"
        f"The {config.subject_role} '{s}' and the {config.object_role} '{o}' are related in these "
        f"sentences. Which relationship is it? Answer the letter ({letters}) then the number of "
        f"the one sentence that most directly states it (e.g. 'a 2'). Rely only on the sentences, "
        f"not background knowledge."
    )
    # Order is load-bearing (fixed 2026-07-27, caught by the project documentation).
    # The lenient clause qualifies what counts as a stated relation, so it must attach to the
    # relation question — not trail after the KIND line, where it read as a qualifier on the
    # condition facet. Rendering the real string is what exposed this; it is invisible in the
    # source, because both blocks are just `user +=`.
    if lenient:
        user += (
            " A relationship counts as stated if a sentence expresses it directly OR through "
            "standard biomedical phrasing — e.g. 'Y, the receptor of X' / 'receptor for X' (X binds "
            "or activates Y), 'Y in an X-dependent manner' (X drives Y), or 'X-derived Y' / 'Y from "
            "X' (X produces Y)."
        )

    # ── pass-2 structured fields ────────────────────────────────────────────────
    # `condition` (all lanes) and `substrate` (the Microbe->Metabolite lane only) ride the SAME
    # pass-2 call rather than a third pass: the sentences are already in the context window, so
    # the marginal cost is output tokens only (measured +130 tok/call for condition, +44 for
    # substrate; 80-token output cap approved, worst case $25.09 A*-scoped).
    #
    # Verbatim is the whole point. `validate_edge` RAISES on a `condition` that is not a
    # literal substring of the cited sentence, so the prompt must demand a copied span, not a
    # paraphrase. This is what stops `condition` being unfalsifiable LLM prose on a
    # provenance-gated graph — the same discipline the sentence citation already carries.
    #
    # `agent` (the converting organism on the CONVERTED_TO lane) is deliberately not asked this
    # showed mean 42.45-way ambiguity, so the field stays null and the loss is recorded in
    # writing rather than filled with a guess.
    kinds = ", ".join(sorted(CONDITION_KINDS))
    user += (
        "\n\nThen, on separate lines, add these fields — omit a line entirely if the sentences "
        "do not state it. Do NOT guess and do NOT paraphrase.\n"
        f"CONDITION: the experimental or physiological condition under which the relationship "
        f"holds, COPIED WORD-FOR-WORD from the sentence you cited (an exact substring of it). "
        f"Omit if the sentence states no condition.\n"
        f"KIND: one of [{kinds}] describing that condition. Only if CONDITION is given.\n"
    )
    if (pair.src_class, pair.dst_class) == (NodeClass.MICROBE, NodeClass.METABOLITE):
        # the CONVERTS lane is a ternary fact (agent, substrate, product) flattened to a binary
        # edge; the substrate is the endpoint the binary edge drops, so it is asked for here.
        user += ("SUBSTRATE: the compound the microbe consumed or converted to produce "
                 f"'{o}', copied word-for-word from the cited sentence. Omit if unstated.\n")
    return system, user


def _first_non_none_letter(config: PairConfig) -> str:
    """The letter of the first real (non-None) edge-type option — the fail-closed type
    for pass 2 (pass 1 already decided the edge exists, so a real type must be emitted)."""
    return next(opt[0] for opt in config.options if opt[1] is not None)


def parse_type_cite(
    text: str, *, src_class: NodeClass, dst_class: NodeClass
) -> tuple[str, Optional[int]]:
    """Parse the pass-2 answer into (non_none_letter, sentence_number_or_None).

    Strips ``<think>``; reads the letter as a token (then a predicate-word fallback) but
    ONLY among the NON-none options, and the number as the first integer token. Fail-closed
    differs from pass 1: because pass 1 already accepted the edge, an unreadable letter must
    still yield a REAL type — so it falls back to the FIRST non-none option letter (not the
    none-letter), with number None."""
    config = PAIR_CONFIG[(src_class, dst_class)]
    non_none_letters = [opt[0] for opt in config.options if opt[1] is not None]
    word_to_letter = {opt[2].lower(): opt[0] for opt in config.options if opt[1] is not None}
    fallback = _first_non_none_letter(config)

    normalized = _strip_think(text or "").lower()
    if not normalized:
        return fallback, None

    letter: Optional[str] = None
    lines = normalized.splitlines()
    first_line = lines[0]
    tokens = [t.strip("()[]{}:;,.\"'`* ") for t in first_line.split()]
    for tok in tokens:
        if tok in non_none_letters:
            letter = tok
            break
    if letter is None:
        for word, lett in word_to_letter.items():
            if word in normalized:
                letter = lett
                break
    if letter is None:
        return fallback, None

    number: Optional[int] = None
    # Scoped to the first line. Pass 2 now emits CONDITION/KIND/SUBSTRATE on
    # subsequent lines, and a condition span routinely contains digits ("48 h", "10 mM"). A
    # whole-text digit search would silently cite the wrong sentence whenever the answer line
    # itself carried no number — a provenance error, not a cosmetic one.
    m = re.search(r"\d+", first_line)
    if m:
        number = int(m.group())
    return letter, number


class Pass2Fields(NamedTuple):
    """The structured pass-2 fields parsed off the answer's trailing lines.

    All three are Optional and default to None: an omitted line is the model saying "the
    sentence does not state this", which is a legitimate answer and must not be filled in."""
    condition: Optional[str] = None
    condition_kind: Optional[str] = None
    substrate: Optional[str] = None


_FIELD_RE = re.compile(r"^\s*(condition|kind|substrate)\s*:\s*(.+?)\s*$", re.IGNORECASE)


def parse_pass2_fields(text: str, *, cited: str) -> Pass2Fields:
    """Parse CONDITION / KIND / SUBSTRATE off a pass-2 answer, VERIFIED AGAINST ``cited``.

     The verbatim check lives here, not only in ``validate_edge``. ``validate_edge`` RAISES on a
    non-verbatim condition, and a raise in the emit loop kills an otherwise-good edge over an
    optional field. So a condition the model paraphrased is DROPPED to None here — the edge still
    emits, it just carries no condition. Fail-open on the optional field, fail-closed on the edge.

    Case is preserved from the RAW text (``parse_type_cite`` lowercases; a lowercased span would
    fail the substring check against a sentence that capitalises). Matching is done on the raw
    line, and the span is accepted only if it appears literally in ``cited``.

     CORRECTED 2026-07-30 — doc-code drift inside a module, and it halted
    The stage-b bake. This paragraph used to read: *"``substrate`` is NOT span-checked —
    ``validate_edge`` requires only a non-empty string for it ... an over-strict check here would
    discard usable values."* That was true when written and became FALSE when the
    ``AGENT / SUBSTRATE — same rule, same reason`` block landed in ``validate_edge``
    (``spine_ontology.py``), which span-checks ``substrate`` exactly like ``condition`` and RAISES.
    Nobody updated this text, so the parser kept passing unchecked model prose into a field that
    then raised three layers down.

    Measured COST: on the 2026-07-30 Stage-B launch the model emitted its own field definition
    (*"The compound the microbe consumed or converted to produce bile acids..."*) and, on another
    row, leaked chain-of-thought (*"...Wait, we are describing conversion to produce indole?
    Actually conversion is f"*). ``validate_edge`` raised, the raise was not isolated per pair, and
    it killed the whole 500-row chunk; at temperature 0 the retry reproduced it exactly, so the
    detached loop made **zero progress across successive invocations while still paying for every
    attempt**. Caught in 3 minutes by watching the launch; unattended it burns ~$25/h forever.

    ``substrate`` is therefore span-checked HERE, on the same fail-open-on-the-field /
    fail-closed-on-the-edge rule as ``condition`` above. ``validate_edge`` remains the authority and
    still raises — this only ensures a paraphrase never reaches it. ``condition_kind`` is validated
    against ``CONDITION_KINDS`` and dropped if unrecognised, and is forced to None when no condition
    survives (``validate_edge`` rejects a kind without a span)."""
    raw = _strip_think(text or "")
    condition = kind = substrate = None
    for line in raw.splitlines()[1:]:
        m = _FIELD_RE.match(line)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip().strip('"\'')
        if not val or val.lower() in {"none", "n/a", "na", "-", "unstated", "omit"}:
            continue
        if key == "condition":
            condition = val if val in (cited or "") else None
        elif key == "kind":
            kind = val.lower() if val.lower() in CONDITION_KINDS else None
        elif key == "substrate":
            substrate = val if val in (cited or "") else None
    if condition is None:
        kind = None
    return Pass2Fields(condition, kind, substrate)


class Pass2Result(NamedTuple):
    """What pass 2 decides: the edge type, the cited sentence, and the optional structured
    fields. A NamedTuple rather than a 2-tuple so a caller that ignores the new fields fails
    LOUDLY at unpack time instead of silently dropping them — the inert-wiring failure mode this
    project has hit five times."""
    edge_type: EdgeType
    cited: str
    condition: Optional[str] = None
    condition_kind: Optional[str] = None
    substrate: Optional[str] = None


def classify_type_cite(
    backend, pair: PairEvidence, *, temperatures: list[float], lenient: bool = False,
    max_new_tokens: int = 1024,
) -> Pass2Result:
    """Pass-2 typing + provenance on an ALREADY-ACCEPTED pair. Samples once per
    temperature (the locked config passes one -> one call), takes the FIRST sample's
    (letter, number), maps the letter to its ``EdgeType`` via ``PAIR_CONFIG``, and cites
    ``pair.sentences[number-1]`` when the number is a valid 1-based index, else
    ``pair.sentences[0]`` (always valid provenance — every candidate sentence contains
    both entities). ALWAYS returns (EdgeType, sentence) — never None, because pass 1
    already decided the edge exists."""
    system, user = build_prompt_type_cite(pair, lenient=lenient)
    label_map = {opt[0]: opt[1] for opt in PAIR_CONFIG[(pair.src_class, pair.dst_class)].options}

    raw = backend.sample(
        system=system, user=user, temperature=temperatures[0], max_new_tokens=max_new_tokens)
    letter, number = parse_type_cite(raw, src_class=pair.src_class, dst_class=pair.dst_class)
    edge_type = label_map[letter]  # parse_type_cite only returns non-none letters

    if number is not None and 1 <= number <= len(pair.sentences):
        cited = pair.sentences[number - 1]
    else:
        cited = pair.sentences[0]
    # structured fields are parsed against the CITED sentence — the span must be verbatim in the
    # provenance that will actually be written, not in some other sentence of the block.
    fields = parse_pass2_fields(raw, cited=cited)
    return Pass2Result(edge_type, cited, fields.condition, fields.condition_kind, fields.substrate)


def extract_edges_two_pass(
    backend, pairs: list[PairEvidence], *, temperatures: list[float], lenient: bool = False,
    max_new_tokens: int = 1024, entailment: bool = False,
    entailment_temperatures: Optional[list] = None, entailment_lanes: Optional[frozenset] = None,
    domain_gate: bool = True, mechanistic_entailment_ok: bool = False, specificity_gate: bool = False,
    entailment_edge_types: Optional[frozenset] = None, cue_gate: bool = False,
) -> ExtractResult:
    """Option-A assembly: a 2-pass composition of Design B.

    PASS 1 (accept/reject, high recall): build the pair's numbered block and run the
    EXISTING ``classify_pair`` (letter-only) over it. ACCEPT -> proceed to pass 2;
    REVIEW/REJECT -> logged, NO pass-2 call, no edge (so pass-2 cost is spent only on
    accepts). PASS 2 (accepted only): ``classify_type_cite`` sets the edge type + the
    cited provenance, then ``emit_edge`` runs the grammar + provenance gate. Pass 2 NEVER
    overturns the accept — it only types + cites — so pass-1 recall is preserved.

    Faithfulness gate (optional, lane-scoped): when ``entailment`` is set, an accepted
    pair whose ``dst_class`` is in ``entailment_lanes`` (None = all lanes; the runner
    passes ``ENTAILMENT_LANES`` = Outcome-only) must additionally pass ``verify_entailment``
    on the CITED sentence — a loose co-occurrence is downgraded to ENTAIL_REJECT and no
    edge is written. The mechanistic lanes bypass the gate, so their cost/recall are
    unchanged. This is what re-enables the Metabolite->Outcome precision gate at scale.

    ``verdicts`` records ``(PairEvidence, PairVerdict)``; the PASS-1 verdict is recorded as
    the pair's verdict, but on an accept the ``edge_type`` is replaced with the PASS-2 type
    (so the audit log reflects the type actually emitted).

    ``backend`` is either a ``RelationBackends(proposer=..., verifier=...)`` pair — the production
    contract, whose construction has already PROVEN the two are different model families — or a bare
    backend. A bare REAL backend with ``entailment=True`` is self-verification and RAISES here, before
    any token is spent (see ``require_independent_verifier``)."""
    if entailment:
        require_independent_verifier(backend, context="extract_edges_two_pass faithfulness gate")
    proposer, verifier = _proposer(backend), _verifier(backend)

    # Guard-rail: re-enabling the entailment gate on a MECHANISTIC lane is a measurement-gated
    # decision (the Outcome-lane result does not transfer). Warn loudly unless the caller has
    # explicitly set mechanistic_entailment_ok=True after measuring. entailment_lanes=None gates
    # ALL lanes (incl. mechanistic), so it trips the guard too.
    if entailment and not mechanistic_entailment_ok:
        mech_gated = (entailment_lanes is None
                      or not MECHANISTIC_ENTAILMENT_LANES.isdisjoint(entailment_lanes))
        mech_etype = bool(entailment_edge_types) and not MECHANISTIC_EDGE_TYPES.isdisjoint(
            entailment_edge_types)
        if mech_gated or mech_etype:
            warnings.warn(
                "mechanistic-lane entailment enabled without a measurement-approved opt-in "
                "(set mechanistic_entailment_ok=True only after measuring entail-reject FP-rate "
                "< 5% AND net-F1 >= no-entailment baseline on a stratified gold subset); the "
                "Outcome-lane result does NOT transfer to mechanistic lanes.",
                stacklevel=2,
            )

    edges: list[SpineEdge] = []
    reviews: list = []
    rejects: list = []
    verdicts: list = []
    off_domain: list = []

    for pair in pairs:
        if domain_gate:
            reason = _pair_off_domain_reason(pair.sentences)
            if reason is not None:
                v = PairVerdict(OFF_DOMAIN, None, [f"off_domain={reason}"], {}, False)
                verdicts.append((pair, v))
                off_domain.append((pair, v))
                continue
        block = "\n".join(f"[{i}] {s}" for i, s in enumerate(pair.sentences, 1))
        cp = CandidatePair(
            pmid=pair.pmid, sentence=block,
            src_class=pair.src_class, src_name=pair.src_name,
            dst_class=pair.dst_class, dst_name=pair.dst_name,
            src_grounding=pair.src_grounding, dst_grounding=pair.dst_grounding,
        )
        verdict = classify_pair(
            proposer, cp, temperatures=temperatures, max_new_tokens=max_new_tokens, lenient=lenient)

        if verdict.verdict == ACCEPT:
            p2 = classify_type_cite(
                proposer, pair, temperatures=temperatures, lenient=lenient, max_new_tokens=max_new_tokens)
            edge_type, cited = p2.edge_type, p2.cited
            # Lane-scoped faithfulness gate on the CITED sentence (the provenance that will
            # be written). Runs only for the configured lanes; a refuted claim never emits.
            if _entailment_applies(pair, entailment, entailment_lanes,
                                   edge_type=edge_type,
                                   entailment_edge_types=entailment_edge_types):
                ecp = CandidatePair(
                    pmid=pair.pmid, sentence=cited,
                    src_class=pair.src_class, src_name=pair.src_name,
                    dst_class=pair.dst_class, dst_name=pair.dst_name,
                    src_grounding=pair.src_grounding, dst_grounding=pair.dst_grounding,
                )
                # VERIFIER, not the proposer: the model that checks the claim must not be the model
                # that made it (proposer != verifier, enforced by RelationBackends construction).
                entailed, ev = verify_entailment(
                    verifier, ecp, _entailment_claim_type(edge_type),
                    temperatures=entailment_temperatures, lenient=lenient)
                if not entailed:
                    verdict = PairVerdict(
                        ENTAIL_REJECT, edge_type,
                        verdict.labels + [f"entailment={ev['entailed']}/{sum(ev.values())}"],
                        verdict.votes, verdict.unanimous)
                    verdicts.append((pair, verdict))
                    rejects.append((pair, verdict))
                    continue
            # Deterministic faithfulness cue-gate ($0): drop an accept whose CITED sentence carries
            # an FP signature (growth-substrate / hedge / mechanistic bare-association). Recall-safe
            # (cues pilot-counted to fire on 0 true edges). Runs on the provenance that would be
            # written, after entailment. Default OFF in the library; the 94k runner turns it ON.
            if cue_gate:
                cue = faithfulness_cue_reason(cited, edge_type)
                if cue:
                    verdict = PairVerdict(CUE_REJECT, edge_type,
                                          verdict.labels + [f"cue={cue}"], verdict.votes,
                                          verdict.unanimous)
                    verdicts.append((pair, verdict))
                    rejects.append((pair, verdict))
                    continue
            # Shared deterministic emit gates (resistance / receptor name-drop) on the CITED sentence —
            # same single-source helper the other extract paths + the batch collector use.
            g = emit_gate_reason(pair.src_class, pair.dst_class, cited)
            if g:
                vc, reason = g
                verdict = PairVerdict(vc, edge_type,
                                      verdict.labels + [reason], verdict.votes, verdict.unanimous)
                verdicts.append((pair, verdict))
                rejects.append((pair, verdict))
                continue
            # Record the PASS-2 type on the verdict so the audit log matches the emitted edge.
            verdict = PairVerdict(ACCEPT, edge_type, verdict.labels, verdict.votes, verdict.unanimous)
            verdicts.append((pair, verdict))
            _edge, _spec = emit_edge_specificity_gated(
                specificity_gate=specificity_gate,
                src_id=pair.src_name, src_class=pair.src_class, src_name=pair.src_name,
                edge_type=edge_type,
                dst_id=pair.dst_name, dst_class=pair.dst_class, dst_name=pair.dst_name,
                pmid=pair.pmid, sentence=cited,
                src_grounding=pair.src_grounding, dst_grounding=pair.dst_grounding,
                condition=p2.condition, condition_kind=p2.condition_kind, substrate=p2.substrate,
            )
            if _spec:                       # specificity_gate ON -> audit-route (never to served edges)
                rejects.append((pair, verdict))
            else:
                edges.append(_edge)
        elif verdict.verdict == REVIEW:
            verdicts.append((pair, verdict))
            reviews.append((pair, verdict))
        else:
            verdicts.append((pair, verdict))
            rejects.append((pair, verdict))

    # AUDIT-ONLY demotion: partition out accepted edges whose lane is audit-only (capability != trust).
    audit_only = [e for e in edges if is_audit_only(e.src.node_class, e.dst.node_class)]
    edges = [e for e in edges if not is_audit_only(e.src.node_class, e.dst.node_class)]
    return ExtractResult(edges=edges, reviews=reviews, rejects=rejects, verdicts=verdicts,
                         off_domain=off_domain, audit_only=audit_only)


@dataclass
class OllamaSpineBackend:
    """Local OpenAI-compatible (Ollama) backend for spine relation sampling.

    Reuses the engine's exported generic helpers (``build_openai_completion_url`` /
    ``extract_openai_message_text``) without modifying it, and returns the raw model
    text — parsing to a label happens in ``parse_spine_label``/``classify_pair``.
"""

    # MedGemma 1.5 4B (latest, released 2026-01-13) — faithful: 0/6 background-knowledge FPs on the
    # contested set, vs the ORIGINAL 4b/1.0.1 which hallucinated 4-6/6. See RUN_CONTEXT + PROGRESS 2026-06-14.
    model_id: str = "medgemma1.5:4b"
    api_base_url: str = "http://localhost:11434/v1"
    api_key: Optional[str] = None
    max_retries: int = HP.Fetch.OLLAMA_MAX_RETRIES
    retry_backoff_seconds: float = HP.Fetch.OLLAMA_RETRY_BACKOFF_SECONDS
    timeout_seconds: int = HP.Fetch.OLLAMA_TIMEOUT_SECONDS
    # Optional side-channel: when set, the response's ``usage`` block is recorded for
    # token/cost metering. NEVER changes sample()'s return type (always str).
    meter: Optional["CostMeter"] = None
    # Thinking-budget control for reasoning models reached via the OpenAI-compat layer
    # (Gemini): "none" disables thinking, "low"/"medium"/"high" scale it. Default None =
    # leave the model's default ON (back-compat). Measured: gemini-3.5-flash on a relation
    # classify call went 280->54 tokens (226 reasoning -> 0) with "none", same correct label
    # -> ~8x cheaper output. Only emitted when set, and never alongside the gpt-5/o* path.
    reasoning_effort: Optional[str] = None
    # Optional sampling controls for local (Ollama) THINKING models. Qwen3 consensus
    # (qwen.readthedocs / vendor quick-ref): temperature 0.6 / top_p 0.95 / top_k 20 / min_p 0 —
    # greedy decoding degrades thinking. Only emitted when set, so the Gemini/greedy paths are
    # byte-identical (they never send these).
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None

    def _build_body(self, *, system: str, user: str, temperature: float,
                    max_new_tokens: int = 200) -> dict:
        # Thinking is ALLOWED by default — the model may reason, then assert the final label
        # (the parser strips <think>...</think> and reads the OpenAI reasoning field).
        # Provider-aware: OpenAI reasoning models (gpt-5*, o*) require max_completion_tokens +
        # reasoning_effort and reject a custom temperature; standard chat models keep
        # max_tokens + temperature. For Gemini via the OpenAI-compat layer, an explicit
        # ``reasoning_effort`` (incl. "none") constrains the thinking budget.
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        if _is_openai_reasoning_model(self.model_id):
            return {
                "model": self.model_id,
                "messages": messages,
                "max_completion_tokens": max_new_tokens,
                "reasoning_effort": self.reasoning_effort or "minimal",
            }
        body = {
            "model": self.model_id,
            "temperature": temperature,
            "max_tokens": max_new_tokens,
            "messages": messages,
        }
        if self.top_p is not None:
            body["top_p"] = self.top_p
        if self.top_k is not None:
            body["top_k"] = self.top_k
        if self.min_p is not None:
            body["min_p"] = self.min_p
        if self.reasoning_effort is not None:
            body["reasoning_effort"] = self.reasoning_effort
        return body

    def sample(self, *, system: str, user: str, temperature: float, max_new_tokens: int = 200) -> str:
        body = self._build_body(
            system=system, user=user, temperature=temperature, max_new_tokens=max_new_tokens
        )
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urlrequest.Request(
            build_openai_completion_url(self.api_base_url),
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        payload = None
        for attempt in range(self.max_retries + 1):
            try:
                with urlrequest.urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urlerror.HTTPError as exc:
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (attempt + 1))
                    continue
                raise RuntimeError(f"http_error:{exc.code}") from exc
            except urlerror.URLError as exc:
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (attempt + 1))
                    continue
                raise RuntimeError(f"network_error:{exc.reason}") from exc
        # Side-channel token/cost metering: record the usage block (if any) without
        # touching the str return value. payload is a dict on success.
        if self.meter is not None and isinstance(payload, dict):
            self.meter.record(self.model_id, payload.get("usage"))
        return extract_openai_message_text(payload)
