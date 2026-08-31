"""Single source of truth for behavioral hyperparameters (thresholds/weights/caps + env-flag
defaults). Companion to src/config.py (which owns versioned artifact PATHS only). Tune HERE.

Two mechanisms:
  (1) numeric/structural tunables live as frozen-dataclass fields on the grouped ``HP`` object;
      each owning module re-aliases its public name to the field (``NAME = HP.Group.NAME``) so the
      literal has ONE home and every existing importer/test is unaffected.
  (2) env-toggle DEFAULTS live in ``FLAG_DEFAULTS`` and are resolved at CALL time via ``resolve_flag``
      (never import-time -> monkeypatch-safe; the 24 EVIDENCE_GRAPH_ flags keep their per-call semantics).

STAYS PUT (deliberately NOT here, per the inventory verdicts in
  - coupled ``_MAX`` normalisers (== max(dict.values())): ``_MECH_ASSAY_TIER_MAX``,
    ``_MECH_VERB_DIRECTNESS_MAX``, ``_MIN_CORR_STEP`` stay beside their source dict;
  - domain lexicons / regexes / label-enum vocab (STAYS_coupled);
  - vendor prices / NCBI rate-limit sleeps / model ids (STAYS_vendor);
  - frozen teacher pins (STAYS_frozen); one-off audit-script argparse defaults (STAYS_oneoff).

Only the 86 ``verdict == "IN"`` values move here (grouped by ``proposed_group``); two inventory rows
each expand into multiple fields (the EvidenceStrength band-threshold row -> TIER_BAND_SINGLE_MAX +
TIER_BAND_MODERATE_MAX; the NER model-id row -> DISEASE_NER_BASE_MODEL + DISEASE_NER_HF_MODEL_ID +
MICROBE_NER_MODEL_ID), so 86 rows -> 89 fields. See the design doc:
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from src.spine_ontology import NodeClass  # for the Relation-lane frozensets (copied verbatim)

_TRUE = {"1", "true", "on", "yes"}
_FALSE = {"0", "false", "off", "no"}


# RETIRED FLAGS — a PIN, not a default.
#
# The failure mode this exists to block. A default in ``FLAG_DEFAULTS`` is only a default: any shell
# that exports the variable silently wins. This project has been burned by exactly that pattern twice
# (the automaton v23-vs-v25 shell pin; ``--attribution-prefilter``), and a third time was live until
# today — ``EVIDENCE_GRAPH_DOMAIN_GATE`` was registered default-False below while BOTH production shells
# exported it to 1. A decision recorded only as a default is therefore not recorded at all.
#
# THE MECHANISM. A flag listed here resolves to its PINNED value regardless of the environment.
# ``resolve_flag`` ignores the env for it and emits a one-time warning naming the ruling, so a shell
# export becomes LOUD-INERT rather than silently authoritative. This is a positive-system list: it
# enumerates the flags whose value is a settled ruling; every other flag keeps normal env semantics.
#
# ANTI-ACCRETION. This mechanism replaces nothing and bounds one thing: it removes the shell's ability
# to override a ruling. To re-enable a pinned flag you delete its entry here — a visible diff carrying
# the ``do_not_re_enable_without`` condition from data/gate_registry.json. That is the whole point.
#
# name -> (pinned_value, ruling)
RETIRED_FLAGS: dict[str, tuple[bool, str]] = {
    "EVIDENCE_GRAPH_DOMAIN_GATE": (
        False,
        "project decision 2026-07-26 — the deterministic paper-level domain gate (registry order 2) is "
        "OFF. Measured, blind-audited: false-DROP 12.5% loose / 11.7% strict (n=120 uniform drops, two "
        "rubrics, Cohen's kappa 0.770) against a <=10% bar => FAILS BOTH; false-KEEP 38.3% "
        "[30.1%, 47.3%] (n=120 uniform keeps, three blind judges). ASYMMETRY IS THE ARGUMENT: a false "
        "KEEP is caught downstream (specificity gate 100% drop-precision, clause gate 108/110, Stage-B "
        "RE), so it costs money; a false DROP happens before extraction and is PERMANENT AND INVISIBLE. "
        "Turning it off returns 32,633 papers for ~+$29-$50 of A*-scoped spend. "
        "Do not re-enable without the condition recorded in data/gate_registry.json order 2 "
        "(`do_not_re_enable_without`)."
    ),
    "EVIDENCE_GRAPH_MECH_ASSAY_DISCRIMINATOR": (
        False,
        "project decision 2026-07-26 — the mechanistic assay-tier term (study_quality, weight "
        "_W_MECH_ASSAY = 0.30) is OFF. THE EVIDENCE IS REFUTED, NOT MERELY ABSENT: a `has_tier` "
        "CONTROL — a bare 0/1 'is this paper labelled?' flag carrying zero quality information — "
        "scored 0.656 (Gold A) / 0.744 (Gold B) and BEAT the score itself "
        "(the project documentation-153). The apparent Gold-A win of 0.641 was a COVERAGE "
        "CONFOUND: with coverage forced to 100% the same measurement fell to 0.463, BELOW CHANCE, and "
        "the pre-registered bar failed on BOTH criteria ('Both criteria fail. The claim is REFUTED', "
        ":322-327; 'The 0.641 was never skill',:331-333). Gold A was later found to hold n=1 "
        "study-quality-relevant negative, making that experiment structurally incapable — so the "
        "honest status is NEVER VALIDLY SHOWN TO HELP. the project documentation already recorded the area "
        "CLOSED / RETIRED ('Do not reopen'); the code returning True was DRIFT AGAINST AN EXISTING "
        "RULING, and it was live (build_served_graph.py and neo4j_load_spine.py both pass assay_tier "
        "non-None). Turning it off is not a downgrade to nothing: control falls through to "
        "_verb_discriminator_enabled, the measured verb-directness term whose EPS is asserted below "
        "the smallest corroboration step. Reversible — strength is recomputed at serve time, never "
        "baked onto an edge. Do not re-enable without a measurement on a gold that contains more "
        "than one study-quality-relevant negative."
    ),
    "EVIDENCE_GRAPH_SENTENCE_DOMAIN_GATE": (
        False,
        "project decision 2026-07-26 — the SENTENCE-level domain gate "
        "(`spine_relation._pair_off_domain_reason`, reached through the `domain_gate=` keyword of the "
        "run_* functions; `scripts/astar_emit.py:86` passed it True) is OFF. This is the SECOND "
        "application of the same `off_domain_reason` lexicon; the 2026-07-26 paper-level ruling "
        "explicitly did NOT cover it, so it was measured on its own frame. Population: pool rows in "
        "the 7 A* lanes where EVERY sentence fires the lexicon; n=400 uniform reservoir; minimum "
        "detectable rate ~0.75%; gate verdict and reason STRIPPED before judging; 8 independent blind "
        "judges biased err-toward-KEEP. FALSE-DROP 173/400 = 43.2% [38.5%, 48.1%] against the 10% bar "
        "the paper-level gate FAILED at 12.5% — it fails by 3.5x. THE LANE BREAKDOWN IS THE ARGUMENT: "
        "Receptor->Outcome 24/24 = 100%, Pathway->Outcome 86%, Metabolite->Receptor 70%, "
        "Metabolite->Outcome 65% — the damage lands precisely on the Outcome-reaching lanes the bake "
        "exists to build, versus 26-28% on the microbe lanes. Worst cues: `overexpress` 76%, "
        "`trypanosom` 100%, `engineered` 58%, `heterolog` 43% — the lexicon fires on host-biology "
        "prose that merely mentions a protein being overexpressed. Blast radius 10,297 drops = 0.451% "
        "of 2,282,539 A*-eligible pool rows => ~4,453 rows [3,962, 4,958] falsely dropped. ASYMMETRY: "
        "this gate fires immediately IN FRONT OF the Stage-B RE classifier, i.e. in front of the exact "
        "precision filter that would catch a false keep, while its own false drops are permanent AND "
        "unrecorded. THE PIN LIVES INSIDE `_pair_off_domain_reason` ITSELF, not at a call site, so a "
        "caller passing `domain_gate=True` is inert rather than authoritative. Cues that DID work and "
        "should survive any future repair: `plant growth` 0/12, `rhizosphere` 0/10, `transformed with` "
        "1/29, `sediment` 2/26. Do not re-enable without a measured false-drop rate at or below 10% on "
        "a frame that reports the Outcome lanes SEPARATELY."
    ),
    "EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER": (
        False,
        "project decision 2026-07-26 — the citation-attribution prefilter (registry order 4) is OFF for "
        "the A* bake. Measured on the actual v23 corpus (papers_v23_union_fulltext.jsonl, reservoir of "
        "4,000 papers -> 38,228 sentences, production SBD_MODE=abbrev + extended=True): the gate calls "
        "835/38,228 = 2.18% of sentences SECONDARY and zeroes their spans; a blind Opus audit of 120 of "
        "those drops finds 67 = 55.8% [46.9%, 64.4%] are the present study's OWN finding. 833 of the 835 "
        "fire on `attributive_structure` ALONE — passive-voice and comparative results prose — with no "
        "citation marker at all. The 23.5% 'relation-plausible' mitigation DOES NOT REPLICATE: it rested "
        "on n=17; on n=67 that subset is 53.7% [41.9%, 65.1%] false-secondary. ASYMMETRY IS THE "
        "ARGUMENT, and it is the same one that retired the domain gate: a strength MIS-COUNT is "
        "recoverable at serve time (provenance_tier / CITED_PROXY read the same span), while a Stage-A "
        "span zero-out is permanent and, worse, INVISIBLE — src/spine_relation.py assigns the `diverted` "
        "audit list to `_diverted` and discards it, so the drops were never persisted (a direct "
        "violation of the Negative-Space Audit Protocol). A default was NOT enough here: "
        "`--attribution-prefilter` is named in the block comment above as one of the two prior "
        "silent-shell-override incidents. Do not re-enable without a measured false-secondary rate "
        "at or below 10% AND a persisted drop ledger."
    ),
}

_RETIRED_WARNED: set[str] = set()


def resolve_flag(name: str, default: bool = False) -> bool:
    """Call-time env resolver: env {1,true,on,yes}->True, {0,false,off,no}->False, unset->default.

    Reads ``os.getenv`` on EVERY call (never cached at import) so ``monkeypatch.setenv`` in the flag
    tests keeps working. Generalises the ``_flag(default=...)`` helper in grounding_mirror.py and
    ``conflict_surfacing_enabled`` in neo4j_load_spine.py.

    EXCEPTION — ``RETIRED_FLAGS`` are PINNED: the env is read only to decide whether to WARN, never to
    decide the value. See the block comment above for why a default was not enough.
"""
    v = os.getenv(name, "").strip().lower()
    pin = RETIRED_FLAGS.get(name)
    if pin is not None:
        pinned, ruling = pin
        env_asked = (v in _TRUE) if pinned is False else (v in _FALSE)
        if env_asked and name not in _RETIRED_WARNED:
            _RETIRED_WARNED.add(name)
            import warnings
            warnings.warn(
                f"{name} is RETIRED and pinned to {pinned}; the environment set it to {v!r} and is "
                f"being IGNORED. {ruling}",
                RuntimeWarning, stacklevel=2)
        return pinned
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    return default


# Grouped tunables (each field's default is copied VERBATIM from its owning module; see inventory).

@dataclass(frozen=True)
class _StudyQuality:
    """src/study_quality.py — EBM corroboration/design/sample thresholds + rank ladders."""
    CORROBORATION_A_MIN: int = 3          # >= 3 distinct PMIDs -> tier A
    CORROBORATION_B_MIN: int = 2          # == 2 distinct PMIDs -> tier B
    CORROBORATION_C_MIN: int = 1          # == 1 distinct PMID  -> tier C
    STRONG_ASSAY_TIER_MIN: int = 5        # assay_tier >= 5 = T5, an alternative-excluding control was
                                          # run (composite one-level bump). Replaced STRONG_STUDY_TYPE_MIN
                                          # in the composite on 2026-07-13 when the MeSH design term was
                                          # dropped as 95.2%-degenerate.
    STRONG_STUDY_TYPE_MIN: int = 4        # AUDIT-ONLY (rank >= 4 = RCT-or-stronger). No scoring function
                                          # reads this any more; retained with the MeSH rank ladder below
                                          # as the canary's measuring instrument.
    LARGE_SAMPLE_MIN: int = 500           # n >= 500 (composite bump; now reads true_N from (:Paper))
    STUDY_TYPE_RANK: dict = field(default_factory=lambda: {
        "meta-analysis": 5,
        "systematic review": 5,
        "randomized controlled trial": 4,
        "clinical trial": 3,
        "cohort": 3,
        "case-control": 2,
        "observational": 2,
        "in vivo": 1,
        "animal": 1,
        "in vitro": 1,
        "review": 1,
    })
    MESH_DESIGN_RANK: dict = field(default_factory=lambda: {
        "randomized controlled trials as topic": 4,
        "double-blind method": 4,
        "random allocation": 4,
        "clinical trials as topic": 3,
        "cohort studies": 3,
        "prospective studies": 3,
        "longitudinal studies": 3,
        "follow-up studies": 3,
        "case-control studies": 2,
        "cross-sectional studies": 2,
        "retrospective studies": 2,
        "in vitro techniques": 1,
        "animals": 1,
        "mice": 1,
        "rats": 1,
    })


@dataclass(frozen=True)
class _EvidenceStrength:
    """src/study_quality.py — association + mechanistic strength weights/caps and display bands."""
    # RENORMALISED 2026-07-14 (0.50/0.30/0.20 -> 0.625/0.375) when the sample_size term was dropped from
    # the live association formula. The two survivors are rescaled by 1/(0.50+0.30) = 1.25, which PRESERVES
    # their ratio exactly (0.50/0.30 == 0.625/0.375 == 5/3), so the renorm is an order-preserving affine
    # rescale on every edge whose true_N was null — i.e. it re-ranks nothing that the dead term was scoring.
    # The rejected 0.60/0.40 alternative has ratio 3/2 and would have SHIFTED design's importance.
    W_CORROBORATION: float = 0.625        # was _W_CORROBORATION (0.50 before the sample-term drop)
    W_DESIGN: float = 0.375               # was _W_DESIGN        (0.30 before the sample-term drop)
    # W_SAMPLE / SAMPLE_CAP: Retired from the live formula 2026-07-14, retained as constants ONLY because
    # scripts/score_strength_poc.py::old_evidence_strength_score imports them to REPRODUCE the historical
    # score for the head-to-head AUC comparison. Deleting them would make that comparison unreproducible.
    # Nothing in src/ reads them any more. Measured cause of death: true_N is null on 457/557 = 82.0%
    # (Wilson 95% [78.6%, 85.0%]) of labeled papers and on 52/52 = 100% of served association edges, so the
    # 0.20 weight contributed exactly 0 and the weights summed to 0.80, not 1. Worse, on the live 18% the
    # term is incommensurable: 46% of the papers carrying a "sample size" are non-human (n=1..10 in-vitro /
    # animal replicate counts) and share a log10 axis with an n=347,633 biobank cohort.
    W_SAMPLE: float = 0.20                # was _W_SAMPLE (LEGACY-ONLY: score_strength_poc comparison scorer)
    CORR_CAP: int = 6                     # was _CORR_CAP (log saturation for #distinct PMIDs)
    SAMPLE_CAP: int = 1000                # was _SAMPLE_CAP (LEGACY-ONLY: as above)
    HEDGE_DISCOUNT: float = 0.55          # was _HEDGE_DISCOUNT
    W_MECH_CORR: float = 0.70             # was _W_MECH_CORR
    W_MECH_ASSAY: float = 0.30            # was _W_MECH_ASSAY
    SENT_SUPPORT_CAP: int = 3             # was _SENT_SUPPORT_CAP
    MECH_DISCRIMINATOR_EPS: float = 0.05  # was _MECH_DISCRIMINATOR_EPS (bound: EPS < _MIN_CORR_STEP)
    MODAL_FRACTION_MAX: float = 0.50      # was _MODAL_FRACTION_MAX
    MODAL_TRIPWIRE_MIN_N: int = 8         # was _MODAL_TRIPWIRE_MIN_N
    # strength_tier() display-binning boundaries (inline literals today); the EPS honesty comment is
    # calibrated against TIER_BAND_SINGLE_MAX (0.45), so promoting them makes the coupling explicit.
    TIER_BAND_SINGLE_MAX: float = 0.45    # single|moderate boundary (score < 0.45 & single -> "single")
    TIER_BAND_MODERATE_MAX: float = 0.66  # high boundary (score >= 0.66 -> "high")
    # RETIRED 2026-07-13 — MECHANISTIC_ASSAY_TIER (the model-system ladder In vitro/Animal/Human -> 1/2/3)
    # is DELETED, not deprecated. It was derived from MeSH descriptors, so it died with the MeSH design
    # drop, and it was 0%-POPULATED in production for its entire life. Its slot in
    # ``evidence_strength_score(assay_tier=...)`` now carries the LLM-labeled T1..T5 mechanistic assay tier
    # from the (:Paper) node, normalised by ``study_quality._ASSAY_TIER_MAX`` (5, a coupled normaliser that
    # stays beside its ladder). Leaving the old max-3 map in place would let a max-3 and a max-5 ladder
    # share one parameter — a silent mis-normalisation, so it is removed rather than kept "just in case".


@dataclass(frozen=True)
class _Relation:
    """study_quality.py / community_membership.py / spine_relation.py + run_spine_* durable defaults."""
    W_VERB: float = 0.70                       # was _W_VERB (study_quality)
    W_SENT: float = 0.30                       # was _W_SENT (study_quality)
    MIN_MICROBES_FOR_COLLECTIVE: int = 2       # was _MIN_MICROBES_FOR_COLLECTIVE (community_membership)
    MECH_VERB_DIRECTNESS: dict = field(default_factory=lambda: {
        "BINDS": 3, "ACTIVATES": 3, "INHIBITS": 3, "CATALYZES": 3, "INACTIVATES": 3,
        "CONVERTS": 2, "CONVERTED_TO": 2, "METABOLIZES": 2, "PRODUCES": 2, "ENCODES": 2, "SUPPRESSES": 2,
        "MODULATES": 1, "TRIGGERS": 1, "ANTAGONIZES": 1, "CROSS_FEEDS": 1, "CONSUMES": 1,
    })
    # spine_relation.py sampling temperature schedules (lists, verbatim)
    TEMPS7: list = field(default_factory=lambda: [0.45, 0.517, 0.583, 0.65, 0.717, 0.783, 0.85])
    ENTAILMENT_TEMPS: list = field(default_factory=lambda: [0.0, 0.3, 0.6])
    # spine_relation.py lane frozensets (verbatim; reference NodeClass from spine_ontology)
    ENTAILMENT_LANES: frozenset = frozenset({NodeClass.OUTCOME})
    AUDIT_ONLY_LANES: frozenset = frozenset({(NodeClass.DRUG, NodeClass.MICROBE)})
    MECHANISTIC_ENTAILMENT_LANES: frozenset = frozenset({
        NodeClass.METABOLITE, NodeClass.RECEPTOR, NodeClass.PATHWAY, NodeClass.DRUG})
    # ALL-LANES faithfulness scope. The union of the Outcome lane and every
    # mechanistic lane — i.e. gate everything. Added because the "mechanistic lanes are precise
    # enough without the gate" assumption was REFUTED by a 40-edge audit of the served slice:
    # mechanistic lanes still ran ~14% clearly-unfaithful (wrong agent, indirect chain,
    # class->member substitution, control mentions). Selected by EVIDENCE_GRAPH_ENTAILMENT_ALL_LANES;
    # the constant is inert until that flag (or an explicit caller) selects it.
    ALL_ENTAILMENT_LANES: frozenset = frozenset({
        NodeClass.OUTCOME, NodeClass.METABOLITE, NodeClass.RECEPTOR,
        NodeClass.PATHWAY, NodeClass.DRUG})
    # scripts/run_spine_batch.py durable run-config
    POLL_INTERVAL: int = 60                    # --poll-interval
    THINKING_BUDGET: int | None = None         # --thinking-budget
    # RETIRED 2026-07-19: was "gemini-3.5-flash". The evidence graph does NOT use Gemini; the Stage-B
    # verifier is the AWS Bedrock gateway model gpt-oss-120b. Repointed so no default
    # invocation resolves to a Gemini model id.
    BATCH_DEFAULT_MODEL: str = "gpt-oss-120b"  # DEFAULT_MODEL
    # scripts/run_spine_overnight.py durable run-config
    OVERNIGHT_CHECKPOINT_EVERY: int = 25       # --checkpoint-every
    MAX_CONSECUTIVE_ERRORS: int = 3            # --max-consecutive-errors
    MAX_NEW_TOKENS: int = 1024                 # --max-new-tokens
    OVERNIGHT_MODEL: str = "medgemma1.5:4b"    # --model
    REASONING_EFFORT: str | None = None        # --reasoning-effort
    # --- 2026-07-13 re-audit: model_backends.py generation knobs (never swept by the inventory) ---
    BACKEND_TEMPERATURE: float = 0.7           # OpenAICompatibleRelationBackend.temperature
    BACKEND_MAX_NEW_TOKENS: int = 16           # OpenAICompatibleRelationBackend.max_new_tokens


@dataclass(frozen=True)
class _Fetch:
    """harvest_pubmed.py / pubmed_efetch.py / spine_relation.py + RAG-verify durable HTTP config."""
    HTTP_TIMEOUT_SECONDS: int = 45         # harvest_pubmed _http_get_json/_text + resolve_pmcid_and_doi
    HTTP_MAX_RETRIES: int = 6              # harvest_pubmed _http_get_json/_text
    EFETCH_PUBMED_CHUNK_SIZE: int = 150    # harvest_pubmed efetch_pubmed_details chunk_size
    IDCONV_CHUNK_SIZE: int = 200           # harvest_pubmed resolve_pmcid_and_doi chunk_size
    EFETCH_BATCH_SIZE: int = 200           # pubmed_efetch DEFAULT_BATCH_SIZE
    EFETCH_TIMEOUT_SECONDS: int = 60       # pubmed_efetch _efetch_xml timeout
    OLLAMA_MAX_RETRIES: int = 2            # spine_relation OllamaSpineBackend.max_retries
    OLLAMA_RETRY_BACKOFF_SECONDS: float = 1.0   # OllamaSpineBackend.retry_backoff_seconds
    OLLAMA_TIMEOUT_SECONDS: int = 120      # OllamaSpineBackend.timeout_seconds
    RAG_VERIFY_TIMEOUT_SECONDS: int = 60   # run_spine_overnight --timeout-seconds
    RAG_API_MIN_DELAY: float = 0.5         # google_rag_verify_graph_api --min-delay
    RAG_API_MAX_DELAY: float = 1.5         # google_rag_verify_graph_api --max-delay
    RAG_BROWSER_MIN_DELAY: float = 3.0     # google_rag_verify_graph_browser --min-delay
    RAG_BROWSER_MAX_DELAY: float = 7.0     # google_rag_verify_graph_browser --max-delay
    # --- 2026-07-13 re-audit: HTTP/transport knobs in modules the 2026-07-10 inventory never SWEPT.
    # Each default is copied VERBATIM (values deliberately NOT unified — unifying two independent knobs
    # would create a coupling that does not exist today and is therefore a behavior change).
    PMC_DOWNLOAD_TIMEOUT_SECONDS: int = 45      # download_pmc_fulltext._download_text timeout
    PMC_DOWNLOAD_MAX_RETRIES: int = 5           # download_pmc_fulltext._download_text max_retries
    MESH_TIMEOUT_SECONDS: int = 45              # fetch_pubmed_mesh.fetch_mesh_batch timeout
    MESH_MAX_RETRIES: int = 4                   # fetch_pubmed_mesh.fetch_mesh_batch retries
    MESH_BATCH_SIZE: int = 200                  # fetch_pubmed_mesh.fetch_mesh batch
    GEMINI_BATCH_TIMEOUT_SECONDS: int = 120     # gemini_batch._default_http (BOTH urlopen call sites)
    ADAPTER_HTTP_TIMEOUT_SECONDS: int = 20      # grounding_adapters._http_get_json/_text timeout
    ADAPTER_HTTP_MAX_RETRIES: int = 2           # grounding_adapters._http_get_json/_text retries
    RESILIENT_TIMEOUT_SECONDS: int = 20         # http_resilience.resilient_get timeout
    RESILIENT_MAX_RETRIES: int = 3              # http_resilience.resilient_get max_retries
    RESILIENT_BACKOFF_BASE: float = 2.0         # http_resilience.resilient_get backoff_base
    RESILIENT_MAX_BACKOFF: float = 120.0        # http_resilience.resilient_get max_backoff
    RESILIENT_RESPECT_RETRY_AFTER: bool = True  # http_resilience.resilient_get respect_retry_after
    HARVEST_RATELIMIT_BACKOFF_CAP: float = 120.0  # harvest_pubmed 429/rate-limit sleep ceiling
    HARVEST_TRANSIENT_BACKOFF_CAP: float = 60.0   # harvest_pubmed transient-error sleep ceiling
    RELATION_HTTP_TIMEOUT_SECONDS: int = 120    # model_backends.OpenAICompatibleRelationBackend urlopen
    RELATION_MAX_RETRIES: int = 2               # model_backends.OpenAICompatibleRelationBackend
    RELATION_RETRY_BACKOFF_SECONDS: float = 1.0  # model_backends.OpenAICompatibleRelationBackend
    REFMAP_BATCH_SIZE: int = 150                # build_refmap_cache efetch batch
    RAG_BROWSER_NAV_TIMEOUT_MS: int = 30000     # google_rag_verify_graph_browser --nav-timeout-ms
    RAG_BROWSER_ANSWER_WAIT_MS: int = 3500      # google_rag_verify_graph_browser answer-settle wait


@dataclass(frozen=True)
class _Grounding:
    """grounding_mirror.py / grounding_specificity.py scalars + Stage-A run-config."""
    MAX_HOPS: int = 8                      # grounding_mirror resolve_canonical max_hops
    DESC_THRESHOLD: int = 40              # grounding_specificity ChEBI generic-class descendant threshold
    DESC_THRESHOLD_GO: int = 50           # grounding_specificity GO-BP roll-up threshold
    DESC_THRESHOLD_DISEASE: int = 150     # grounding_specificity MONDO/DOID generic-outcome threshold
    IC_GENERIC_THRESHOLD: float = 0.40    # grounding_specificity Seco-IC generic cutoff (audit/eval)
    STAGE_A_CHECKPOINT_EVERY: int = 500   # run_stage_a_pairs --checkpoint-every
    MAX_VALIDATE: int = 5000              # run_stage_a_pairs --max-validate
    VALIDATE_WORKERS: int = 8             # run_stage_a_pairs --validate-workers
    FORKPOOL_WORKERS: int = 3             # run_stage_a_forkpool --workers
    # --- 2026-07-13 re-audit ---
    MAX_CONSECUTIVE_ERRORS: int = 8       # run_stage_a_pairs.run_stage_a max_consecutive_errors
    NORMALIZE_MAX_VARIANTS: int = 24      # grounding_normalization._MAX_VARIANTS
    ENCODER_MAX_LENGTH: int = 64          # gpu_encoder_scorer tokenizer truncation cap
    ADAPTER_ROWS_CAP: int = 10            # grounding_adapters OlsAdapter rows=
    ADAPTER_SIZE_CAP: int = 10            # grounding_adapters UniProtAdapter size=
    # grounding_validator.py — the LLM-tier gate knobs. Centralized deliberately: an earlier session
    # inline. A vote rule / effort / threshold is exactly the class of value that must be visible here.
    VALIDATOR_SYNONYM_K: int = 12                  # curie_synonyms(k=)
    VALIDATOR_REASONING_EFFORT: str = "medium"     # GeminiPreFilterBackend.reasoning_effort
    VALIDATOR_MAX_WORKERS: int = 8                 # GeminiPreFilterBackend.max_workers
    VALIDATOR_VOTES: int = 2                       # GeminiPreFilterBackend.votes (2-vote unanimous-NO)
    VALIDATOR_MAX_NEW_TOKENS: int = 256            # GeminiPreFilterBackend.max_new_tokens
    VALIDATOR_ENCODER_THRESHOLD: float = 0.5       # LocalGPUEncoderBackend.threshold
    VALIDATOR_LONG_SURFACE_MIN_CHARS: int = 12     # needs_validation long-surface gate
    VALIDATOR_SHORT_ACRONYM_MAX_ALPHA: int = 5     # needs_validation short-acronym gate
    VALIDATOR_DROPPED_EXAMPLES_CAP: int = 25       # ValidationStats.dropped_examples cap
    # ── abstention handling ──────────────────────────────────────────────────────
    # Ported from verify_relations_posthoc.py after the 50,764-answer relation-gate window. RETRY
    # prevents stalling on transient noise; the driver's GUARD prevents poisoning the append-only
    # bake cache. Both are needed — the relation gate could not complete with only the guard.
    # 20/20 relation-gate abstentions resolved on a single re-ask, which is why 1 and not 3: a
    # second retry buys little and doubles the recall exposure of a re-asked abstention landing NO.
    VALIDATOR_ABSTENTION_RETRIES: int = 1          # GeminiPreFilterBackend.abstention_retries
    VALIDATOR_ABSTENTION_RETRY_BACKOFF_S: float = 2.0   # seconds between abstention re-asks
    # No abort threshold lives here, deliberately. A threshold is only interpretable against a
    # baseline measured on THIS prompt and THIS resolved model id, so it is read from the baseline
    # artifact `artifacts/astar_bake/VALIDATOR_ABSTENTION_BASELINE.json`
    # . Putting a number here would let the bake inherit
    # the relation gate's 0.185%, which was measured on a three-way YES/NO/UNCLEAR relation prompt —
    # a different instrument answering a different question.
    BRANDNAME_MIN_LEN: int = 3            # build_brandname_deny common-word length lower bound
    BRANDNAME_MAX_LEN: int = 14           # build_brandname_deny common-word length upper bound
    # abbrev_resolver label-MISMATCH DROP scope. POSITIVE-SYSTEM enumeration: list the
    # lanes the new disease-vs-disease drop is ON for, not the ones it is off for. Outcome only,
    # because that is the lane it was built and measured for. Widening this is a real decision with a
    # measured cost: on the 530-row RE set an all-lane setting dropped 9/305 gold-TRUE rows, 8 of them
    # Metabolite/Drug — and 5 of those 8 were CORRECT grounding catches sitting on relation-TRUE rows
    # (tdca->tidiacic, bsh->bacillithiol, psa->polysialic acid, bas->barium sulfide, ampc->amoxicillin).
    # Those are recorded as findings for a metabolite-lane audit, NOT shipped as drops.
    ABBREV_LABEL_DROP_LANES: tuple = ("Outcome",)


@dataclass(frozen=True)
class _Subagent:
    """Which Claude tier each dispatched-subagent ROLE runs on.

    Measured 2026-07-25, not assumed. Two byte-identical grounding-judge batches were sent to Sonnet
    and Opus: 14 real corpus bindings (8 verified-wrong + 6 correct) and 12 adversarial MINIMAL PAIRS
    where each surface appears in both senses (`asd` = atrial septal defect on an echo sentence AND
    autism on a p-cresol sentence), so surface-level pattern-matching scores 50% by construction.
    Result: 26/26 both models, zero divergence, including the context-only class the project documentation calls
    "requires a strong LLM" (cfs = disease vs cell-free supernatant). Honest resolution limit:
    rule-of-three on n=26 bounds the error at <= 11.5%, so this shows no observed difference, not
    equality — hence the split below is by ROLE, not a blanket downgrade.

    JUDGE/CLASSIFY -> Sonnet. Per-item verdicts against supplied evidence; the measured task.
    ADJUDICATE     -> Opus. Deciding BETWEEN conflicting verdicts, and every blind independent audit
                      that gates a quality claim. the project documentation requires proposer != verifier, and an
                      adjudicator must not be the same tier it is adjudicating — that is the whole
                      point of the independence, and it was never covered by the measurement above.
"""
    GROUNDING_JUDGE: str = "sonnet"        # (surface, CURIE, sentence) -> correct sense?
    DOMAIN_CLASSIFY: str = "sonnet"        # outcome in/out-of-domain, lane triage, mechanical fan-out
    STAGE_A_TRIAGE: str = "sonnet"         # Stage-A Part-2 relevance/coherence/specificity triage
    BLIND_AUDIT: str = "opus"              # the independent auditor that gates a quality claim
    ADJUDICATOR: str = "opus"              # Tier-3 rulings; resolves judge disagreement
    # rule-of-three 95% upper bound on the observed 0/26 error rate — recorded so the next session
    # tightens it with more items instead of re-deriving that 26/26 does not mean "identical".
    JUDGE_PARITY_N: int = 26
    JUDGE_PARITY_ERROR_UPPER_BOUND: float = 0.115


@dataclass(frozen=True)
class _NER:
    """dict_ner.py hygiene knobs + text_ner_minerva.py model selection defaults."""
    MIN_SURFACE_LEN: int = 3              # dict_ner is_usable_surface min_len
    REJECT_AMBIGUOUS: bool = True         # dict_ner is_usable_surface reject_ambiguous (default-ON)
    HOMOGRAPH_MAX_LEN: int = 4            # dict_ner _HOMOGRAPH_MAX_LEN
    DISEASE_NER_MODE: str = "scibert_adapter"        # text_ner_minerva --disease-ner-mode
    DISEASE_NER_BASE_MODEL: str = "allenai/scibert_scivocab_uncased"          # --disease-ner-base-model
    DISEASE_NER_HF_MODEL_ID: str = "Francesco-A/BiomedNLP-PubMedBERT-base-uncased-abstract-bc5cdr-ner-v1"  # --disease-ner-hf-model-id
    MICROBE_NER_MODEL_ID: str = "OpenMed/OpenMed-NER-SpeciesDetect-PubMed-335M"  # --microbe-ner-model-id
    UMLS_LINKER: str = "on"              # text_ner_minerva --umls-linker
    DEFAULT_NER: str = "dict"            # scripts/run_spine_batch.py --ner


@dataclass(frozen=True)
class _Harvest:
    """harvest_pubmed.py corpus-shaping defaults + text_ner_minerva sentence-chunking window."""
    ESEARCH_PAGE_SIZE: int = 5000        # harvest_pubmed _esearch_ids_window page_size
    FROM_YEAR: int = 1900                # harvest_pubmed --from-year (== the production 6-19 floor; 2015 was an arbitrary radiomics-template leftover — C1 2026-07-16)
    RETMAX: int = 200                    # harvest_pubmed --retmax
    LANGUAGE: str = "english"            # harvest_pubmed --language
    CHUNK_MAX_WORDS: int = 100           # text_ner_minerva _chunk_long_sentence max_words
    CHUNK_STRIDE: int = 70               # text_ner_minerva _chunk_long_sentence stride
    # sentence_segmenter's own max_words. Kept a SEPARATE field from CHUNK_MAX_WORDS even though both
    # are 100 today: they are independent knobs on different call paths, and folding them into one would
    # silently couple them so that tuning the NER chunker also moved the segmenter. That is a behavior
    # change, and this refactor is behavior-neutral by construction.
    SEGMENTER_MAX_WORDS: int = 100       # sentence_segmenter.segment_sentence_spans / segment_sentences


@dataclass(frozen=True)
class _Cost:
    """cost/throughput caps (no effect on extracted output — concurrency/batch/ceiling knobs)."""
    BATCH_DISCOUNT: float = 1.0          # cost_meter CostMeter.__init__ batch_discount
    GROUNDING_MAX_WORKERS: int = 10      # hybrid_ner GroundingGate.resolve_many max_workers
    NER_BATCH_SIZE: int = 4              # text_ner_minerva NER batch sizes (--ner-batch-size et al.)
    OVERNIGHT_BATCH_DISCOUNT: float = 1.0  # run_spine_overnight --batch-discount
    RAG_MAX_PROMPTS: int = 1100          # google_rag_verify_graph_api --max-prompts
    RAG_MAX_COST: float = 5.0            # google_rag_verify_graph_api --max-cost ($ ceiling)


@dataclass(frozen=True)
class _MinervaJoin:
    """src/minerva_join.py — MINERVA outcome-granularity join thresholds + admit TUIs.

    # UNVERIFIED — illustrative calibration; re-calibrate vs real UMLS MRHIER when MINERVA data lands.
"""
    BROAD_DESCENDANT_THRESHOLD: int = 100  # subtree size ABOVE which a disease is an umbrella
    SHALLOW_DEPTH_MAX: int = 2             # <= this many hops from the ontology root => top-level
    ADMIT_SEMANTIC_TYPES: frozenset = frozenset({"T047", "T191", "T019", "T190", "T048"})


@dataclass(frozen=True)
class _DomainGate:
    """src/domain_context_gate.py — MeSH-heading domain in/out sets (curated, verbatim)."""
    OFF_DOMAIN_MESH: frozenset = frozenset({
        "aquaculture", "penaeidae", "fishes", "fish diseases", "shellfish", "crustacea", "shrimp",
        "plant roots", "rhizosphere", "soil microbiology", "soil", "wastewater", "sewage",
        "bioreactors", "industrial microbiology", "food microbiology", "fermented foods",
        "wine", "beer", "biofuels", "bioremediation", "marine biology", "seawater",
    })
    IN_DOMAIN_MESH: frozenset = frozenset({
        "humans", "gastrointestinal microbiome", "gastrointestinal tract", "microbiota",
        "intestines", "intestinal mucosa", "colon", "mice", "rats", "murine",
        "host-pathogen interactions", "germ-free life",
    })


@dataclass(frozen=True)
class _EvidenceConflict:
    """src/evidence_conflict.py — noisy-OR per-source random-error prior."""
    DEFAULT_RAND: float = 0.35            # was _DEFAULT_RAND (belief = 1 - rand**n)


@dataclass(frozen=True)
class _ExternalFacts:
    """Reserved home for externally-imposed vendor facts (API prices, NCBI rate-limit sleeps, model
    ids) IF/when any are surfaced. None are surfaced yet: per the STAYS_vendor verdict every vendor
    fact stays in its owning module (cost_meter PRICE_TABLE, harvest/pubmed_efetch politeness sleeps,
    OllamaSpineBackend.model_id) where it is overridable per-run. This is NOT a tunables block.
"""
    pass


@dataclass(frozen=True)
class _ProofLayer:
    """src/prooflayer_adapter.py — the evidence graph -> ProofLayer receipt adapter.

    Only the knobs that change WHICH provenance reaches a receipt. The ProofLayer wire format
    (canonical-JSON, sha256, verdict grid) is a FROZEN contract, never a tunable — it lives in the
    prooflayer package and is deliberately absent here.
"""
    # Cap on (pmid, sentence) provenance pairs fetched per claim. A spine edge carries at most
    # neo4j_load_spine.MAX_SENTENCES (25) pairs, so 200 admits ~8 fully-evidenced edges per claim
    # before truncation. A LIMIT is required: an unbounded UNWIND over a hub metabolite (LPS has 12
    # PMIDs on one edge and dozens of edges) would inflate the receipt without adding grounding.
    MAX_EVIDENCE_BUNDLES: int = 200
    # POSITIVE ENUMERATION of the provenance tiers admissible as receipt evidence. The loader stamps
    # e.provenance_tier PRIMARY (the citing paper's own finding) | CITED_PROXY (marker-only support,
    # kept but excluded from primary_support) | SECONDARY (attributed restatement — diverted from the
    # primary graph unless EVIDENCE_GRAPH_LOAD_SECONDARY is on). SECONDARY is NOT admissible: its apparent
    # multi-PMID corroboration is citation-inflated. EVIDENCE_GRAPH_PROOFLAYER_PRIMARY_ONLY narrows this
    # further to PRIMARY alone.
    ADMISSIBLE_PROVENANCE_TIERS: frozenset = frozenset({"PRIMARY", "CITED_PROXY"})
    # Which edges may cite a claim. "endpoints" (default) = an edge is evidence only if BOTH of its
    # endpoints are among the claim's entities — i.e. the edge IS the claim. "mentions" = any edge
    # touching any one entity.
    #
    # This is a PRECISION knob on the provenance itself, not a display preference. Under "mentions",
    # the claim "LPS activates TLR4" gets cited by the sentence behind
    # `porphyromonas gingivalis -PRODUCES-> lps` — a sentence that MENTIONS lps but does not ASSERT
    # the claim. ProofLayer's grounding primitive cannot catch that (its PROOF.md is explicit that it
    # checks surface-form overlap, not semantic equivalence), so the scoping must happen HERE, at
    # retrieval. "endpoints" degrades to "mentions" for a claim carrying <2 entities, where no edge
    # can have both endpoints in the set.
    EDGE_SCOPE: str = "endpoints"


@dataclass(frozen=True)
class _HP:
    StudyQuality: _StudyQuality = field(default_factory=_StudyQuality)
    EvidenceStrength: _EvidenceStrength = field(default_factory=_EvidenceStrength)
    Relation: _Relation = field(default_factory=_Relation)
    Fetch: _Fetch = field(default_factory=_Fetch)
    Grounding: _Grounding = field(default_factory=_Grounding)
    Subagent: _Subagent = field(default_factory=_Subagent)
    NER: _NER = field(default_factory=_NER)
    Harvest: _Harvest = field(default_factory=_Harvest)
    Cost: _Cost = field(default_factory=_Cost)
    MinervaJoin: _MinervaJoin = field(default_factory=_MinervaJoin)
    DomainGate: _DomainGate = field(default_factory=_DomainGate)
    EvidenceConflict: _EvidenceConflict = field(default_factory=_EvidenceConflict)
    ExternalFacts: _ExternalFacts = field(default_factory=_ExternalFacts)
    ProofLayer: _ProofLayer = field(default_factory=_ProofLayer)


HP = _HP()


# Env-flag DEFAULTS — the 24 distinct EVIDENCE_GRAPH_* toggles, each recorded with its TRUE current default
# (read from the flag's live resolver in the source module). Boolean flags -> bool; the 3 string/enum
# flags -> their default string; the dual-default flag -> its base (function-level) default, documented.
# Consumers resolve booleans at call time via ``resolve_flag(name, FLAG_DEFAULTS[name])``.
FLAG_DEFAULTS: dict[str, object] = {
    # --- default-OFF booleans (unset -> False) ---
    "EVIDENCE_GRAPH_CONFLICT_SURFACING": False,        # neo4j_load_spine.conflict_surfacing_enabled (T8)
    "EVIDENCE_GRAPH_CONFLICT_REPORT": False,           # neo4j_load_spine.conflict_report_enabled
    "EVIDENCE_GRAPH_LOAD_SECONDARY": False,            # neo4j_load_spine.load_secondary_enabled
    "EVIDENCE_GRAPH_NER_HARDENED": False,              # dict_ner.ner_hardened_enabled (T5)
    # spine_relation.build_prompt: the v2 lenient clause. Default OFF until the gold census says it
    # raises recall WITHOUT costing precision — a pass-1 prompt that accepts more is trivially
    # "better" on recall and is exactly how a provenance-gated graph fills with non-mechanism.
    "EVIDENCE_GRAPH_PASS1_LENIENT_V2": False,          # spine_relation.build_prompt lenient clause version
    # grounding_specificity.metabolite_slot_reason — a Metabolite endpoint must be small-molecule
    # grounded (CHEBI/HMDB/LIPIDMAPS) and must not be a host peptide hormone whatever the namespace.
    # A*-scoped candidates: 13,277 UniProtKB-in-metabolite-slot + 3,452 GLP-1 (CHEBI:80270) = 16,729.
    "EVIDENCE_GRAPH_METABOLITE_CLASS_GATE": True,
    "EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER": False,     # citation_attribution.attribution_prefilter_enabled (T3)
    # abbrev_resolver.divert_abbrev_mismatch_spans — DOCUMENT-SCOPE abbreviation prefilter, wired
    # 2026-08-04 into `spine_relation.group_pairs_by_distinct` (the shared chokepoint).
    # DEFAULT TRUE, and the reasons are asymmetric to the usual posture:
    #   * the verdict ladder is ALREADY lane-scoped by a measured ruling (ABBREV_LABEL_DROP_LANES =
    #     ("Outcome",) — an all-lane setting dropped 9/305 gold-TRUE rows, 8 Metabolite/Drug);
    #   * every arm short of an explicit DROP keeps the span, so the recall fence is structural;
    #   * every drop is CAPTURED to an audit record, which converts the project documentation's
    #     "permanent and invisible" false-drop into a reviewable one.
    # Honest limit on the evidence: the supporting measurement is n=37 bindings (MISMATCH
    # precision 10/10, 0/21 false fires, 2026-07-25). That is THIN for a drop gate. The captured
    # drops owe a blind audit before the next paid bake; if false-drop exceeds 10% this flag is
    # pinned OFF in RETIRED_FLAGS rather than tuned.
    "EVIDENCE_GRAPH_ABBREV_PREFILTER": True,           # abbrev_resolver.abbrev_prefilter_enabled
    # ADJACENT-HEAD-NOUN GUARD — adjacent_head_guard.guard_enabled. Default ON.
    # Two arms, each scoped by node class, which is the recall argument: INVERTING fires only on
    # Pathway/Complex ("intestinal barrier DYSFUNCTION" -> the CURIE asserts the intact process),
    # GENIC only on protein classes and only when the gene word is the IMMEDIATELY next token.
    # Shipped after the contextual validator was measured against the external expert's 182
    # endpoints and caught 2 of the 31 surviving errors (100% recall-safe, 22.0% catch) —
    # an internal audit artifact
    "EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD": True,        # adjacent_head_guard.guard_enabled
    # ARM 3 (receptor + 'signaling|pathway' -> the span is the Pathway). DEFAULT OFF: the expert
    # marked 5 of those 6 items UNSURE and only 1 WRONG, and an unsure is not a verdict. Wired and
    # measurable so the decision is a flag flip with evidence, not a code change.
    "EVIDENCE_GRAPH_ADJACENT_HEAD_GUARD_RETYPE": False,  # adjacent_head_guard.retype_arm_enabled
    # registry record; the PIN is what enforces it, because a default alone was silently overridden by
    # `export EVIDENCE_GRAPH_DOMAIN_GATE=1` in run_v23_pass.sh / run_v17_chain.sh.
    "EVIDENCE_GRAPH_DOMAIN_GATE": False,               # run_stage_a_* domain gate — PINNED OFF (RETIRED_FLAGS)
    # The SECOND application of the same off_domain_reason lexicon, at SENTENCE level, reached via the
    # run_* `domain_gate=` keyword. Measured separately (43.2% false-drop, n=400 blind) and PINNED OFF.
    # The pin lives INSIDE spine_relation._pair_off_domain_reason, so `domain_gate=True` is inert.
    "EVIDENCE_GRAPH_SENTENCE_DOMAIN_GATE": False,      # PINNED OFF (RETIRED_FLAGS)
    "EVIDENCE_GRAPH_SKIP_GROUNDING_VALIDATION": False, # run_stage_a_* skip paid validator (bare-truthiness)
    "EVIDENCE_GRAPH_FUSED_EXTRACTION": False,          # run_spine_batch.fused_enabled (1-pass classify_multi vs 2-pass)
    "EVIDENCE_GRAPH_CLASS_GATE": False,                # run_stage_a_pairs free precision rules (bare-truthiness)
    "EVIDENCE_GRAPH_BRANDNAME_GATE": False,            # grounding_specificity brandname deny (bare-truthiness)
    # 2026-07-20: flipped OFF->ON (operator-approved). With it off the co-assertion key ignored the
    # dst, so "Roseburia produces butyrate and Bacteroides produces acetate" recorded a FABRICATED
    # roseburia<->bacteroides clique on unrelated products. It was default-off only to reproduce the
    # deployed audit metadata byte-for-byte; the served graph is being rebuilt from a fresh subset
    # run, so that compat reason has expired and the correct semantics become the default.
    "EVIDENCE_GRAPH_CO_ASSERT_DST": True,              # co_assertion._include_dst_enabled
    # hand receptor lexicon (45 CURIEs) with the mirror-derived set MINUS the 135 class-denylisted
    # gene segments, lifting the family from 45 to ~1,793. DEFAULT TRUE because the scope change is
    # approved, not experimental.
    # Every number computed before this flip used the hand-only family (79 served receptor
    # nodes). Re-run a historical measurement with EVIDENCE_GRAPH_RECEPTOR_FAMILY_UNION=0 rather than by
    # editing code — that is the whole reason this is a registered flag and not a hardcoded union.
    "EVIDENCE_GRAPH_RECEPTOR_FAMILY_UNION": True,      # astar_probe.load_families receptor family v2
    "EVIDENCE_GRAPH_COMMUNITY_COUNT_GUARD": False,     # community_membership._count_guard_enabled (T9)
    "EVIDENCE_GRAPH_MECH_ASSAY_DISCRIMINATOR": False,  # study_quality._mech_assay_discriminator_enabled (T7)
    "EVIDENCE_GRAPH_METABOLIC_DIRECTION": False,       # spine_relation._direction_detect_enabled (T9)
    "EVIDENCE_GRAPH_ENTAILMENT_ALL_LANES": False,      # spine_relation.resolve_entailment_lanes — gate ALL lanes, not Outcome-only
    "EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL": False,       # download_pmc_fulltext._resolve_prose_faithful
    "EVIDENCE_GRAPH_HARVEST_REPRODUCIBLE": False,      # harvest_pubmed._harvest_reproducible_enabled
    "EVIDENCE_GRAPH_GROUNDING_DETECT_HOMONYMS": False, # grounding_mirror._flag (build path, default=False)
    "EVIDENCE_GRAPH_GROUNDING_HOLD_HOMONYMS": False,   # grounding_mirror._flag (resolve path, default=False)
    "EVIDENCE_GRAPH_OBO_BROAD_SYNONYMS": False,        # build_grounding_mirror OBO RELATED/BROAD/NARROW ingest (Lane 1 class 4; default EXACT-only)
    "EVIDENCE_GRAPH_PROOFLAYER_PRIMARY_ONLY": False,   # prooflayer_adapter.primary_only_enabled: narrow receipt evidence to e.provenance_tier='PRIMARY' (drop CITED_PROXY marker-only support); default OFF = HP.ProofLayer.ADMISSIBLE_PROVENANCE_TIERS
    # --- default-ON booleans (unset -> True) ---
    "EVIDENCE_GRAPH_SEMANTIC_GATE": True,              # grounding_specificity kill-switch (default "on" -> enabled)
    "EVIDENCE_GRAPH_STRENGTH_VERB_DISCRIMINATOR": True,  # study_quality._verb_discriminator_enabled (default "on")
    "EVIDENCE_GRAPH_GROUNDING_CANONICALIZE": True,     # grounding_mirror._flag(..., default=True) (T6 CURIE fold)
    "EVIDENCE_GRAPH_GROUNDING_NORMALIZE": True,        # grounding_mirror._flag(..., default=True) (Lane 1 query-time structural normalization)
    "EVIDENCE_GRAPH_PARTNER_RESCUE": True,             # grounding_specificity.partner_context_rescues (Lane 2: cognate-receptor + generic-GO pass-through; default ON)
    "EVIDENCE_GRAPH_DUAL_GROUNDING": True,             # dual_grounding.resolve_span_candidates (Lane 3: context-aware class-overlap resolver in _to_spine_spans; default ON)
    "EVIDENCE_GRAPH_TAXON_RANK_TAG": True,             # grounding_specificity: KEEP high-rank taxa + emit a rank tag (roll-up sub-layer) instead of dropping; default ON, =0 restores the legacy order+ drop
    "EVIDENCE_GRAPH_MIRROR_HYGIENE": True,             # mirror_hygiene.hygiene_block: block dirty vocab at BUILD time (adjective/HP-modifier/generic-head/enzyme-morph); measured 1,007 rows @ ZERO gold-recall cost; default ON
    "EVIDENCE_GRAPH_ENUM_GUARD": True,                 # sentence_segmenter: suppress an `_ENUM` clause cut that is inside brackets or closes a coordinated list. Default ON — it only ever REMOVES cuts, so it can add text back to a truncated provenance sentence but never take any away
    "EVIDENCE_GRAPH_SBD_REPAIR_TILES": False,          # sentence_segmenter.repair_mid_clause_tiles: merge an over-split mid-clause tile (lowercase start / unbalanced closer) back into its predecessor. Default OFF pending the two-arm measurement — it changes what Stage-B READS, since a repaired unit may exceed SEGMENTER_MAX_WORDS
    # --- string/enum flags (real default is a mode string, NOT a bool; keep their enum resolvers) ---
    "EVIDENCE_GRAPH_SBD_MODE": "legacy",               # text_ner_minerva split_sentences (legacy|abbrev; prod setdefaults 'abbrev')
    "EVIDENCE_GRAPH_PROVENANCE_SCOPE": "sentence",     # spine_relation._resolve_provenance_scope (sentence|clause; prod setdefaults 'clause')
    # Provider for the ask layer. Default `gemini` — UNCHANGED behaviour, and deliberately so:
    # the Bedrock path is BUILT but NOT ADOPTED until narration quality is measured against the
    # citation rule. Flipping this to "bedrock" swaps `/api/ask/nl`'s route+narrate onto the
    # OpenAI-compatible Bedrock gateway (BEDROCK_BASE_URL + BEDROCK_API_KEY) so the spend lands on
    # Bedrock credit instead of the Gemini key.
    #
    # The model ID moves with the provider. `EVIDENCE_GRAPH_ASK_MODEL` defaults to a Gemini id; setting
    # the provider to bedrock without also setting a gateway model id is a configuration error and
    # `_client()` raises rather than sending a Gemini id to Bedrock and getting an opaque 404.
    "EVIDENCE_GRAPH_ASK_PROVIDER": "gemini",
    "EVIDENCE_GRAPH_ASK_MODEL": "gemini-3.1-flash-lite",   # app/backend/ask_nl._model(): the model that ROUTES a
                                              # plain-language question to a graph query and NARRATES
                                              # the returned rows. Never generates biology — it sees
                                              # only retrieved rows — so this is a cost/latency knob,
                                              # not a quality gate on the graph. Flash tier by default.
    "EVIDENCE_GRAPH_HARVEST_SORT": "pmid",             # harvest_pubmed._esearch_sort_key (e.g. pub_date)
    # --- BUILD-PROVENANCE IDENTITY — declarative, not behavioral -------------------
    # These change no gate and no threshold; they change what an emitted edge SAYS about its own
    # origin (spine_pipeline.default_gate_stack_version / default_run_manifest_id, stamped on every
    # edge). They are registered here anyway because the registry is a POSITIVE system: every
    # EVIDENCE_GRAPH_ flag read in code is enumerated, and carving out an exemption class is how the next
    # unrecorded shell export (the automaton v23-vs-v25 pin, the EVIDENCE_GRAPH_JATS_PROSE_FAITHFUL corpus
    # parse) goes unnoticed again. The defaults below are the SENTINELS, not None: "nobody declared
    # this" must be a readable value on the edge, distinguishable from an absent stamp.
    # GroundingUnit.curie_label is POPULATED in the bake path. Edges built before it were validated
    # by a prompt carrying a bare CURIE — measured Pathway false-drop 69.4% [61.5%, 76.3%] n=147,
    # Receptor 25.9% [16.3%, 38.4%] n=58 (declared-not-wired #9).
    # The store is deliberately two-population and this stamp is how a reader tells them apart:
    #    * 408,721 KEEP verdicts were earned under the STARVED prompt and RETAINED — label injection
    #      flips 0/93 correct KEEPs (Wilson CI to 4.0%), so re-running them was measured pointless.
    #    * every DROP verdict (25,546) was PURGED and is re-judged under the fixed prompt, as is
    #      every unit validated from here on.
    # Recorded, not silent: an undocumented split is what this project has already watched decay
    # through three contradictory doc states.
    "EVIDENCE_GRAPH_GATE_STACK_VERSION": "v23-stack:labelfix",   # spine_pipeline.default_gate_stack_version
    "EVIDENCE_GRAPH_RUN_MANIFEST_ID": "unmanifested",  # spine_pipeline.default_run_manifest_id
    # --- dual-default flag: base/function-level default is OFF (via study_quality._env_flag, which
    #     resolve_flag mirrors); the served-graph build + Neo4j load use the SEPARATE resolver
    #     study_quality.modal_tripwire_enabled_by_default() which defaults ON. That dual resolver STAYS
    #     in study_quality.py — a single registry default cannot represent both, so this records the base.
    "EVIDENCE_GRAPH_STRENGTH_MODAL_TRIPWIRE": False,
    # --- A* lane-set selection -----------------------------------------------------
    # Which lanes `run_astar_bake.py scope` walks. The default is the shipped seven and is asserted
    # byte-identical to `astar_probe.LANES` — an extension must be asked for, never inherited.
    #   ""      -> LANES                 (shipped default)
    #   "1"     -> LANES + EXTRA_LANES
    #   "only"  -> EXTRA_LANES alone     (a new bake dir must not re-scope, and re-pay for, lanes
    #                                     already validated in astar_bake / astar_bake_rec)
    "EVIDENCE_GRAPH_LANES_EXT": "",
    # Comma-separated lane TAGS withheld from a run, logged BY NAME so an absent lane is never
    # mistaken for one that scoped to zero. Currently used to hold `MetTrans`: set-semantics
    # (node identity = accession, class = set) moves its admitted population +44% — 17,087 ->
    # 24,680 pool rows — because the 122 Receptor+Transporter accessions (ligand-gated ion
    # channels) newly satisfy the Transporter side. The other six extension lanes move <=0.7%.
    # Running it before the schema lands would pay for a validate the schema change invalidates.
    "EVIDENCE_GRAPH_LANES_HOLD": "",
}


# Legacy env namespace tripwire — migration guard with an expiry; the retired prefix lives in data/.
# The flag namespace was renamed to `EVIDENCE_GRAPH_*` on 2026-08-31; the prefix it replaced is
# recorded in `data/legacy_flag_prefixes.json`, not here. `resolve_flag` reads `os.getenv(name)`, so
# a shell or `.env` still exporting an OLD name does not error — the lookup simply misses and the
# flag falls back to its registered default. That failure is SILENT, and the project documentation already
# records two on-conditions where exactly this class of miss cost a run (a skip-grounding flag
# leaking into an A* bake; a validator id that made zero API calls and failed open). A rename that
# can silently revert 75 flags to their defaults is the same shape at 75x the blast radius, so it
# is made loud instead.
#
# This raises rather than warns because the condition is one-time and self-clearing: rename the key
# and it never fires again. A warning is swallowed by pytest capture and by systemd's journal.
#
# Remove this block once no environment carries the old prefix — it is a migration guard with an
# expiry, not a permanent feature. It is the sole entry in the project documentation that is not
# frozen history.
_LEGACY_PREFIX_FILE = Path(__file__).resolve().parents[1] / "data" / "legacy_flag_prefixes.json"


def _retired_prefixes() -> tuple[str, ...]:
    """Read the retired prefixes from data/, never from a literal here.

    A literal would be rewritten to the CURRENT prefix by the public exporter's name substitution,
    turning this guard into a check that fires on every legitimate variable. The file is absent from
    the public tree by design, where the guard has nothing to catch.
"""
    try:
        import json as _json
        doc = _json.loads(_LEGACY_PREFIX_FILE.read_text(encoding="utf-8"))
        return tuple(doc.get("retired_prefixes", ())), str(doc.get("renamed_to", ""))
    except (OSError, ValueError):
        return (), ""


def assert_no_legacy_flag_env(environ: "dict[str, str] | None" = None) -> None:
    """Raise if any retired-prefix variable is still exported.

    Called at import so it cannot become declared-not-wired. Pass `environ` to test it.
"""
    prefixes, new_prefix = _retired_prefixes()
    if not prefixes:
        return
    env = os.environ if environ is None else environ
    stale = sorted(k for k in env if k.startswith(prefixes))
    if not stale:
        return
    renamed = ", ".join(
        f"{k} -> {new_prefix}{k[len(next(p for p in prefixes if k.startswith(p))):]}" for k in stale)
    raise RuntimeError(
        f"{len(stale)} retired environment variable(s) are still set and are being IGNORED by "
        f"resolve_flag, which would silently revert them to registry defaults. Rename them in your "
        f"shell and in the gitignored .env: {renamed}")


assert_no_legacy_flag_env()
