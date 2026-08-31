"""Stage A — dict-first NER over the corpus -> pairs.jsonl (resumable)..

A1: the mirror Aho-Corasick DictionaryMatcher exact-matches each sentence -> grounded spans
(instant — a hit already carries its CURIE). A2 (optional, --gliner): GLiNER on the gaps via
``dual_filter`` (dict-priority + longest-match). Per paper: group_pairs_by_distinct -> PairEvidence
-> appended to pairs.jsonl. Then feed Stage B:

    run_spine_batch.py --batch-submit --pairs-file <pairs.jsonl> --confirm-run   # thinking ON by default

Resumable + crash-safe: per-paper, write pairs -> fsync -> checkpoint processed PMIDs to
<out>_state.json every --checkpoint-every (default 500). A re-run skips processed PMIDs, seeding the
processed set from the STATE **and from the OUTPUT FILE** -- the output is fsync'd per paper and is
therefore the authoritative record of completion, while the state lags by up to checkpoint_every.
CORRECTED 2026-07-27: this docstring previously claimed "a kill loses at most the in-flight paper".
It was FALSE -- a measured kill/resume test found 92 PMIDs re-processed (11.7% duplicated work) --
and the output-seeding above is the repair.
Full-text aware: uses full_text_path / <full-text-dir>/<pmcid>.txt when present, else abstract.

    python scripts/run_stage_a_pairs.py \
        --corpus artifacts/papers_v23_union_fulltext.jsonl \
        --automaton artifacts/grounding/ner_automaton_v5.pkl \
        --out artifacts/stage_a/pairs_v3_fulltext.jsonl --checkpoint-every 500
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from src.artifact_utils import iter_jsonl  # noqa: E402
from src.dict_ner import DictionaryMatcher, dual_filter  # noqa: E402
from src.paper_text_utils import paper_text  # noqa: E402
from src.span_cleanup import (  # noqa: E402
    is_enzyme_name_substring, is_nonprose_identifier_substring, object_hygiene_ok)
from src.spine_ontology import NodeClass, SpineEntitySpan  # noqa: E402
from src.spine_relation import group_pairs_by_distinct, pair_to_dict  # noqa: E402
from src.abbrev_resolver import drain_abbrev_drops  # noqa: E402
from src.adjacent_head_guard import drain_drops as drain_head_drops  # noqa: E402
from src.text_ner_minerva import split_sentences  # noqa: E402
from src.config import CANONICAL_AUTOMATON, CANONICAL_MIRROR  # noqa: E402  (single-source version control; see src/config.py)
from src.run_manifest import emit_manifest  # noqa: E402
from src.hyperparams_config import HP  # noqa: E402


def _load_env_key(env_file: str, key_name: str) -> str:
    """Load ``env_file`` with OVERRIDE (a valid key wins over a stale shell var) and return the key.
    Value is never printed. Mirrors scripts/tier3_precision_smoke.py + grounding_validator_probe.py."""
    p = Path(env_file)
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip('"').strip("'")
    return os.environ.get(key_name, "").strip()


def _spec_pass_predicate(apply_spec_gate: bool = True):
    """The $0 null-CURIE + specificity gate as a standalone predicate, SHARED by the paid
    ``finalize_with_validation`` path and the $0 ``finalize_spec_only`` path so the two can never
    drift. Reproduces the production/canary config (deny-sets always on; brand-name gate default-OFF
    unless EVIDENCE_GRAPH_BRANDNAME_GATE)."""
    os.environ.setdefault("EVIDENCE_GRAPH_SBD_MODE", "abbrev")
    os.environ.setdefault("EVIDENCE_GRAPH_NER_HARDENED", "1")
    from src.grounding_specificity import endpoint_specificity_reasons, production_semantic_config  # noqa: PLC0415
    cfg = production_semantic_config()

    def spec_pass(p: dict) -> bool:
        # null-CURIE gate: an endpoint with no CURIE cannot be a grounded graph node -> drop the pair.
        # The intentional ungrounded-Pathway hop is PRESERVED in the raw --out (Stage-B / audit-only).
        for _side in ("src", "dst"):
            _cur = p.get(f"{_side}_grounding")
            if not _cur or str(_cur).strip().lower() == "none":
                return False
        if not apply_spec_gate:
            return True
        r = endpoint_specificity_reasons(
            src_grounding=p.get("src_grounding"), src_surface=p.get("src_name"),
            dst_grounding=p.get("dst_grounding"), dst_surface=p.get("dst_name"),
            src_class=p.get("src_class"), dst_class=p.get("dst_class"),
            semantic_config=cfg, sentence=(p.get("sentences") or [""])[0])
        return not r
    return spec_pass


def _class_gate_predicate(*, enable_rule_p: bool = False):
    """The $0 grounding-validator class gate (``build_class_gate`` rules C/M/O/Q; rule P **RETIRED
    2026-07-14 — data/gate_registry.json order 12**, never applied to any pool, and the parameter is kept
    only so importers do not break) as a per-PAIR predicate, SHARED between the
    retro applier and ``finalize_spec_only`` so the two can never drift
    -- the same discipline as ``_spec_pass_predicate``.

    These are the FREE precision rules that historically lived ONLY inside the paid
    ``finalize_with_validation`` path, so ``--skip-validation`` dropped them along with the paid
    Gemini call (unbundled 2026-07-08). ``class_ok(pair) -> False`` iff EITHER endpoint is a
    cross-ontology CLASS error (macromolecule->metabolite, disease-word->non-synonym ChEBI,
    clinical-modifier/organism-binomial->disease-code). Recall-safe by construction (0 recall loss
    measured on the n=121 blind set). ``class_inconsistent`` keys off the CURIE prefix, so a pair
    missing a ``*_class`` field is still gated correctly."""
    from src.grounding_validator import build_class_gate  # noqa: PLC0415
    from src.grounding_specificity import (  # noqa: PLC0415
        COGNATE_LIGAND_CLASS_SURFACES, is_specific_receptor)
    gate = build_class_gate(enable_rule_p=enable_rule_p)

    def class_ok(p: dict) -> bool:
        # Lane 2 classgate carve-out: a bacterial PAMP ligand ('bacterial lipoprotein', a
        # TLR2 agonist) grounded to a ChEBI metabolite is dropped by Rule Q (macromolecule->metabolite,
        # the surface ends in '...protein'), but a PAMP ligand paired with its pattern-recognition
        # RECEPTOR is the mission's LPS->TLR4-analog BINDS edge. Waive the class-drop for that endpoint
        # ONLY when its PARTNER is a grounded specific Receptor — so Rule Q's precision on genuine
        # protein mis-groundings (selenoprotein/collagen) and lipoprotein->non-receptor is preserved.
        partner_receptor = {
            "src": is_specific_receptor(p.get("dst_grounding"), p.get("dst_class")),
            "dst": is_specific_receptor(p.get("src_grounding"), p.get("src_class")),
        }
        for _side in ("src", "dst"):
            surf = p.get(f"{_side}_name")
            cur = p.get(f"{_side}_grounding")
            if surf and cur and gate(surf, cur, p.get(f"{_side}_class") or ""):
                if surf.strip().lower() in COGNATE_LIGAND_CLASS_SURFACES and partner_receptor[_side]:
                    continue                        # PAMP ligand -> PRR: keep this endpoint
                return False
        return True
    return class_ok


def finalize_spec_only(raw_out: str, filtered_out: str, *, apply_spec_gate: bool = True,
                       apply_class_gate: bool = False, triage_keeplist=None) -> dict:
    """    through the FREE null-CURIE + specificity gate, write the survivors, with NO paid LLM validator
    and no API key. This is what runs in --skip-validation mode so the free precision gate is not
    skipped along with the paid one; it is also the retroactive $0 cleaner for an already-extracted
    raw pool (`--finalize-only <raw> --skip-validation`). Deterministic, streamed (O(1) RAM).

    ``apply_class_gate`` (default OFF, 2026-07-08 unbundle) ALSO runs the $0 class gate (rules
    C/M/O/Q, rule P excluded) that historically lived only inside the paid path -- so a
    ``--skip-validation`` run gets the free precision rules too. Spec gate runs FIRST; the class gate
    only judges spec survivors.

     Tier-1 outcome out-of-domain gate (wired 2026-07-27). ``src.mirror_hygiene.outcome_out_of_domain``
    had NO production caller for six days — defined, exported, unit-tested, and applied by nothing, so
    the outcome-lane curation was producing a denylist that no code read. THIS is its site, and the
    reason is the TIER split in the project documentation: TIER-0 is ``(surface, CURIE)``-keyed and MUST run at
    automaton-build time because the surface->CURIE binding is the thing it denies, and that binding no
    longer exists once a pool row is written. TIER-1 is BARE-CURIE — the surface is the disease's own
    full name — so it is a set-membership test over ``src_grounding``/``dst_grounding``, fields every
    row already carries. Running it here, on the finished pool, means a curation verdict lands without
    a mirror rebuild, an automaton rebuild, or a re-extraction, and BEFORE any Stage-B token is spent
    on an off-scope disease.

    Drops are written to ``<filtered_out>.ood_drops.jsonl`` — the Negative-Space Audit Protocol
    applies: a gate that only ever reports what it kept can never prove its own rationale."""
    from src.mirror_hygiene import outcome_out_of_domain  # noqa: PLC0415
    from src.stagea_triage import is_triaged_in  # noqa: PLC0415 (Stage-A Part-2 override)
    spec_pass = _spec_pass_predicate(apply_spec_gate)
    class_ok = _class_gate_predicate() if apply_class_gate else None
    t0 = time.time()
    raw = 0
    kept = 0
    spec_dropped = 0
    class_dropped = 0
    ood_dropped = 0
    recovered = 0
    Path(filtered_out).parent.mkdir(parents=True, exist_ok=True)
    ood_path = f"{filtered_out}.ood_drops.jsonl"
    with open(filtered_out, "w", encoding="utf-8") as fh, \
            open(ood_path, "w", encoding="utf-8") as ofh:
        for p in iter_jsonl(raw_out):
            raw += 1
            # Stage-a part-2 override: a pair the Sonnet triage adjudicated a REAL edge is RECOVERED even
            # though a deterministic gate dropped it — the context-dependent residual is the LLM tier's
            # call, never a substring rule's (a wrongly-dropped edge is lost forever). No-op without a
            # keep-list. Same contract as the domain gate's `triage_override`.
            triaged = is_triaged_in(p, triage_keeplist)
            if not spec_pass(p) and not triaged:
                spec_dropped += 1
                continue
            if class_ok is not None and not class_ok(p) and not triaged:
                class_dropped += 1
                continue
            # TIER-1: only an OUTCOME endpoint can be out-of-domain. Checking the CURIE without
            # checking the class would let a metabolite CURIE that happens to sit in the denylist
            # drop a mechanistic pair — the denylist is scoped to diseases by construction.
            ood = next((g for cls, g in ((p.get("src_class"), p.get("src_grounding")),
                                         (p.get("dst_class"), p.get("dst_grounding")))
                        if cls == "Outcome" and outcome_out_of_domain(g)), None)
            if ood is not None and not triaged:
                ood_dropped += 1
                ofh.write(json.dumps({**p, "_gate": "outcome_out_of_domain", "_curie": ood},
                                     ensure_ascii=False) + "\n")
                continue
            if triaged:
                recovered += 1
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")
            kept += 1
    return {
        "mode": "spec_only_zero_cost" + ("_plus_classgate" if apply_class_gate else ""),
        "raw_pairs": raw,
        "spec_gate_kept": raw - spec_dropped,
        "spec_gate_dropped": spec_dropped,
        "spec_gate_drop_rate": round(spec_dropped / max(1, raw), 4),
        "class_gate_dropped": class_dropped,
        "class_gate_drop_rate": round(class_dropped / max(1, raw), 4),
        "outcome_ood_dropped": ood_dropped,
        "outcome_ood_drop_rate": round(ood_dropped / max(1, raw), 4),
        "outcome_ood_drops_path": ood_path,
        "triage_recovered": recovered,
        "final_kept": kept,
        "est_cost_usd": 0.0,
        "seconds": round(time.time() - t0, 1),
        "filtered_out": filtered_out,
    }


def finalize_with_validation(raw_out: str, filtered_out: str, *, api_key: str,
                             max_workers: int = HP.Grounding.VALIDATE_WORKERS,
                             max_validate: int = HP.Grounding.MAX_VALIDATE,
                             apply_spec_gate: bool = True, backend=None, model=None, api_base_url=None,
                             hold_out: str = "artifacts/negative_space_audit/drops_validator.jsonl") -> dict:
    """Final Stage-A precision pre-filter: raw pairs -> ($0 specificity gate) -> contextual grounding
    validator -> cleaned ``filtered_out``. The $0 gate runs FIRST so the paid validator never pays to
    re-judge garbage the free gate already removes. LOSS-AVERSE guard: aborts if the triaged (paid)
    count would exceed ``max_validate`` (raise it explicitly to run at scale). Returns funnel stats."""
    from src.grounding_validator import (GroundingValidator, build_validator_backend,  # noqa: PLC0415
                                         DEFAULT_VALIDATOR_MODEL, build_curie_labeler, needs_validation)
    spec_pass = _spec_pass_predicate(apply_spec_gate)

    t0 = time.time()
    raw = 0
    gate_kept: list[dict] = []
    for p in iter_jsonl(raw_out):
        raw += 1
        if spec_pass(p):
            gate_kept.append(p)

    # loss-averse cost guard: count distinct groundings that WOULD be validated before spending.
    seen_units = set()
    for p in gate_kept:
        for pfx in ("src", "dst"):
            surf, cur, cls = p.get(f"{pfx}_name"), p.get(f"{pfx}_grounding"), p.get(f"{pfx}_class")
            if surf and cur and needs_validation(surf, cur, cls):
                seen_units.add((surf.strip().lower(), cur, ((p.get("sentences") or [""])[0]).strip()))
    if len(seen_units) > max_validate:
        raise SystemExit(
            f"REFUSING to validate {len(seen_units):,} groundings > --max-validate {max_validate:,} "
            f"(~${len(seen_units)*0.0012:,.0f} paid). Raise --max-validate to run at scale, or --skip-validation.")

    # Only a backend WE construct is a real HTTP client; an injected one is the test/dry-run double
    # (no meter, no model_id) and must not trip the no-op tripwire below.
    _built_real_backend = backend is None
    if backend is None:
        base_url = api_base_url or os.environ.get("BEDROCK_BASE_URL")
        if not base_url:
            raise SystemExit("BEDROCK_BASE_URL not set (Gemini retired) — pass api_base_url or set the env "
                             "so the validator runs on a Bedrock model.")
        backend = build_validator_backend(api_key=api_key, api_base_url=base_url,
                                          model=model or DEFAULT_VALIDATOR_MODEL, max_workers=max_workers)
    gv = GroundingValidator(backend, describe_curie=build_curie_labeler())
    kept, stats = gv.filter_pairs(gate_kept)

    # SILENT-NO-OP TRIPWIRE. The validator is fail-open by design: a failed request KEEPS
    # the grounding. So a bad model id / base URL does not error — it quietly keeps EVERYTHING while
    # still reporting `endpoints_validated > 0`. Measured: the short id "gpt-oss-120b" (vs the gateway
    # "openai.gpt-oss-120b") produced exactly that, passing known wrong-senses through. Triaged work
    # with ZERO API calls is that signature and can only mean the backend never ran — fail LOUD.
    _cost_probe = backend.cost_summary() if _built_real_backend else {"calls": -1}
    if stats.pairs_triaged > 0 and _cost_probe.get("calls", 0) == 0:
        raise SystemExit(
            f"VALIDATOR NO-OP: triaged {stats.pairs_triaged:,} pairs / {stats.endpoints_validated:,} "
            f"groundings but made 0 API calls — the backend never ran and fail-open kept everything. "
            f"Check the model id is the GATEWAY form (model={getattr(backend, 'model_id', '?')!r}) and "
            f"that the base URL is reachable. REFUSING to emit a 'validated' pool that was not validated.")

    Path(filtered_out).parent.mkdir(parents=True, exist_ok=True)
    with open(filtered_out, "w", encoding="utf-8") as fh:
        for p in kept:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")

    # HOLD: never discard a wrong-sense grounding — write EVERY dropped pair (+gate/reason)
    # to the Negative-Space sink so it is recoverable (a later batch re-ground, no pipeline re-run). The
    # count invariant below is the disconfirmation: a broken HOLD path fails LOUD, it never loses drops.
    Path(hold_out).parent.mkdir(parents=True, exist_ok=True)
    with open(hold_out, "w", encoding="utf-8") as fh:
        for d in stats.dropped_pairs:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    held = sum(1 for line in open(hold_out, encoding="utf-8") if line.strip())
    if held != stats.pairs_dropped:
        raise ValueError(f"HOLD invariant violated: {held} held != {stats.pairs_dropped} dropped "
                         f"({hold_out}) — refusing to trust a run that lost drops.")

    cost = backend.cost_summary()
    funnel = {
        "raw_pairs": raw,
        "spec_gate_kept": len(gate_kept), "spec_gate_dropped": raw - len(gate_kept),
        "pairs_triaged": stats.pairs_triaged,
        "triage_rate_of_gate_kept": round(stats.pairs_triaged / max(1, len(gate_kept)), 3),
        "distinct_groundings_validated": stats.endpoints_validated,
        "validator_dropped_pairs": stats.pairs_dropped,
        "validator_held_pairs": held,
        "validator_hold_file": str(hold_out),
        "final_kept": stats.pairs_kept,
        "api_calls": cost["calls"], "est_cost_usd": cost["est_cost_usd"],
        "seconds": round(time.time() - t0, 1),
        "filtered_out": filtered_out,
        "dropped_examples": stats.dropped_examples[:12],
    }
    Path(filtered_out).with_suffix(".funnel.json").write_text(
        json.dumps(funnel, ensure_ascii=False, indent=1))
    return funnel


def _resolve_text(paper: dict, full_text_dir=None) -> str:
    """Full text when available (full_text_path, or <full_text_dir>/<pmcid>.txt), else title+abstract."""
    p = paper
    if full_text_dir and not paper.get("full_text_path"):
        pmcid = str(paper.get("pmcid") or "").strip()
        if pmcid:
            cand = Path(full_text_dir) / f"{pmcid}.txt"
            if cand.exists():
                p = dict(paper)
                p["full_text_path"] = str(cand)
    text, _source = paper_text(p)
    return text


def _to_spine_spans(nerspans: list, sentence: str = "") -> list:
    """A dict/dual NerSpan -> one provenance-safe SpineEntitySpan per (class, curie) candidate
    (already grounded; canonical = matched surface so the relation prompt stays readable).

 G3: each candidate passes ``object_hygiene_ok`` (the SAME single-source gate
    hybrid_ner applies to open-vocab proposals) before it becomes a span — so a generic ChEBI/
    UniProt surface that GROUNDS but carries no specific identity ("metabolites"->CHEBI:25212,
    "molecules"->CHEBI:25367, "lipids", bare "receptor") is dropped here too, instead of leaking
    into the production graph as a node. Qualified forms ("short-chain fatty acids") are kept.

    later-44c: ``sentence`` (the source sentence the spans came from) enables the enzyme-name
    substring guard — a Metabolite/Drug span that is the substrate-name PREFIX of an enzyme name
    ('salicylate' in 'salicylate hydroxylase', 'ginsenoside rb1' in 'ginsenoside rb1
    beta-glucosidase') is dropped, since it is part of an ENZYME mention, not a standalone entity."""
    from src.dual_grounding import resolve_span_candidates  # noqa: PLC0415 (Lane 3: context-aware class-overlap resolver)
    out: list = []
    for ns in nerspans:
        # Dual-grounding resolver (Lane 3): keep role polysemy in full (simvastatin = Drug + Metabolite),
        # drop an adjudicated disease homograph's spurious Metabolite (Outcome retained), else KEEP_ALL.
        # No-op raw fan-out when EVIDENCE_GRAPH_DUAL_GROUNDING is off. Dict path has no in-situ class -> None.
        for cls_value, curie in resolve_span_candidates(ns.surface, ns.candidates, sentence):
            node_class = NodeClass(cls_value)
            if not object_hygiene_ok(ns.surface, node_class):
                continue
            if node_class in (NodeClass.METABOLITE, NodeClass.DRUG) and is_enzyme_name_substring(
                sentence, ns.start, ns.end
            ):
                continue
            # 2026-07-20: span inside a URL / accession code -> character coincidence, not a
            # mention. ALL classes. 0 net-new false-drops measured on the 305 gold TRUE rows.
            if is_nonprose_identifier_substring(sentence, ns.start, ns.end):
                continue
            out.append(SpineEntitySpan(
                text=ns.surface, start=ns.start, end=ns.end,
                node_class=node_class, canonical=ns.surface.lower(),
                grounding=curie, matched_synonym=ns.surface.lower(), score=1.0))
    return out


def stage_a_paper_pairs(paper: dict, matcher: DictionaryMatcher, *, gliner=None, full_text_dir=None,
                        attribution_prefilter=None):
    """Run dict-first NER over one paper and return its PairEvidence list.

    ``attribution_prefilter`` (T3, default None -> env ``EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER``, default
    OFF) diverts SECONDARY (attributed-restatement) sentences to audit-only BEFORE the paid Stage-B
    RE/RAG stage; the divert happens inside ``group_pairs_by_distinct`` so both extraction paths
    share one gate."""
    pmid = str(paper.get("pmid") or "")
    # abbrev_aware=True routes to the offset-preserving segmenter: keeps genus abbreviations (S./E./L.)
    # intact so mid-sentence names don't orphan a fragment (measured: fragment-start 15.0%->2.0% on
    # full text) while every unit stays a VERBATIM substring of the source (provenance-safe). 2026-07-04h.
    sentences = list(split_sentences(_resolve_text(paper, full_text_dir), abbrev_aware=True))
    spans_per_sentence = []
    for s in sentences:
        nerspans = dual_filter(s, matcher, gliner(s)) if gliner is not None else matcher.match(s)
        spans_per_sentence.append(_to_spine_spans(nerspans, s))
    # cross-clause cartesian false pairs (the rhizobium-etli multi-citation tear) are dropped and
    # provenance is bound to the minimal clause. Env-reversible: EVIDENCE_GRAPH_PROVENANCE_SCOPE=sentence
    # restores the legacy full-sentence cartesian.
    return group_pairs_by_distinct(spans_per_sentence, sentences, pmid=pmid,
                                   provenance_scope=os.environ.get("EVIDENCE_GRAPH_PROVENANCE_SCOPE", "clause"),
                                   attribution_prefilter=attribution_prefilter)


def _write_state(state_path: Path, processed: set, counts: dict) -> None:
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"processed_pmids": sorted(processed), **counts}), encoding="utf-8")
    os.replace(tmp, state_path)


def run_stage_a(*, corpus: str, automaton_path: str | None = None, out: str,
                checkpoint_every: int = HP.Grounding.STAGE_A_CHECKPOINT_EVERY,
                full_text_dir=None, gliner=None,
                max_consecutive_errors: int = HP.Grounding.MAX_CONSECUTIVE_ERRORS,
                attribution_prefilter=None, shard_index: int = 0, shard_count: int = 1,
                limit_papers: int = 0, domain_gate: bool = False, domain_classifier=None,
                matcher: "DictionaryMatcher | None" = None) -> int:
    """Resumable A1 pass. Returns the number of PairEvidence appended THIS run (0 if all processed).

    Memory: the corpus is STREAMED line-by-line via ``iter_jsonl`` (O(1) RAM), so a multi-GB
    full-text corpus never materialises as a ~4-8GB list — Stage A fits an 8GB host. ``shard_count``>1
    with a per-shard ``out`` runs M disjoint low-RAM workers in parallel (idx % shard_count ==
    shard_index); concatenate the shard outputs (disjoint PMIDs, no dedup)."""
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    state_path = out_path.parent / (out_path.stem + "_state.json")
    # Negative-space sidecar for the abbreviation prefilter. Named off the SAME stem as the pool so a
    # run's drops can never be paired with the wrong pool file.
    drops_path = out_path.parent / (out_path.stem + ".abbrev_drops.jsonl")
    head_drops_path = out_path.parent / (out_path.stem + ".head_guard_drops.jsonl")

    processed: set = set()
    if state_path.exists():
        processed = set(json.loads(state_path.read_text()).get("processed_pmids", []))

    # ── RESUME REPAIR — seed `processed` from the OUTPUT, not only from the state ──
    # Measured DEFECT, not a theoretical one. Rows are written and fsync'd PER PAPER, but the state
    # file is only rewritten every ``checkpoint_every`` papers (default 500). So a kill leaves up to
    # 500 papers whose rows are durable on disk but whose PMIDs are absent from the state — and the
    # resume re-processes them and appends their rows a SECOND time.
    #
    # The module docstring claimed "a kill loses at most the in-flight paper". That is false, and it
    # was believed because the state files' existence was taken as evidence that resume worked.
    # A two-phase kill/resume test measured it: 786 PMIDs in the pre-kill segment, 896 in the
    # resumed segment, **92 PMIDs in BOTH** — 11.7% duplicated work, on a run killed 92 papers past
    # its last checkpoint. Exactly the mechanism above.
    #
    # The output file is the authoritative record of completion, because it is the thing that is
    # fsync'd per paper. Reading its PMIDs makes resume exact regardless of checkpoint cadence, and
    # it is self-healing: it repairs a state file that is stale for ANY reason, not just this one.
    # Cost is one streaming pass over an existing shard (no parse of the full row — the pmid field is
    # extracted without building the whole object where possible).
    #
    # Harm bounded, for the record: duplicated pool rows waste Stage-B tokens but do NOT corrupt
    # support counts — `edge_identity` keys on (pmid, sentence) and collapses them. Wasted spend, not
    # wrong data. That is why this is a repair and not a stop-the-line defect.
    if out_path.exists() and out_path.stat().st_size:
        recovered = 0
        with out_path.open(encoding="utf-8") as _fh:
            for _line in _fh:
                if not _line.strip():
                    continue
                try:
                    _pmid = str(json.loads(_line).get("pmid") or "").strip()
                except json.JSONDecodeError:
                    continue          # a torn final line from a hard kill — skip, do not abort
                if _pmid and _pmid not in processed:
                    processed.add(_pmid)
                    recovered += 1
        if recovered:
            print(f"[stage-a] resume: recovered {recovered:,} completed PMIDs from the output that "
                  f"the state file had not checkpointed", flush=True)

    # ``matcher`` injected (fork-COW: the parent loads the 960MB automaton ONCE and forked workers
    # inherit it read-only via copy-on-write) OR loaded here from ``automaton_path`` (legacy per-shard
    # path, each worker its own copy). Injecting avoids N x 2.24GB private copies at high worker counts.
    if matcher is None:
        matcher = DictionaryMatcher.from_cache(automaton_path)
    domain_verdict = None
    domain_keeplist = frozenset()
    if domain_gate:
        from src.domain_context_gate import (  # noqa: PLC0415
            paper_domain_verdict as domain_verdict, load_domain_keeplist)
        # Sonnet-triage keep-list (scripts/domain_triage.js output): PMIDs the batch triage adjudicated
        # in-domain among the deterministic drops -> override the drop. Absent file = empty (no-op).
        domain_keeplist = load_domain_keeplist(_ROOT / "data" / "domain_triage_keeplist.json")
    appended = 0
    consecutive_errors = 0
    off_domain_skipped = 0
    t0 = time.time()
    done_since_ckpt = 0

    with out_path.open("a", encoding="utf-8") as fh:
        for idx, paper in enumerate(iter_jsonl(corpus, shard_index=shard_index, shard_count=shard_count)):
            pmid = str(paper.get("pmid") or "").strip()
            if not pmid or pmid in processed:
                continue
            # $0 domain gate (opt-in): drop off-domain papers (recombinant/environmental/plant/food/
            # engineered) BEFORE extraction so they emit no pairs. Marks the pmid processed (a resume
            # won't re-judge). Recall-safe on the caught classes (0 false-positive in the 50-paper audit).
            if domain_verdict is not None:
                v = domain_verdict(paper.get("title"), paper.get("abstract"),
                                   paper.get("mesh") or paper.get("mesh_terms") or [],
                                   classifier=domain_classifier, pmid=pmid, keeplist=domain_keeplist)
                if not v.keep:
                    processed.add(pmid)
                    off_domain_skipped += 1
                    continue
            try:
                pairs = stage_a_paper_pairs(paper, matcher, gliner=gliner, full_text_dir=full_text_dir,
                                            attribution_prefilter=attribution_prefilter)
                for pe in pairs:
                    fh.write(json.dumps(pair_to_dict(pe), ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())          # pairs durable BEFORE the checkpoint claims the pmid
                # §3 Principle 1: drain the abbreviation-prefilter drops to a sidecar and persist
                # them PER PAPER, not at the end — an aborted run must not take its own negative
                # space with it, and a resume must not re-emit what is already recorded. Opened
                # only when a paper actually dropped something, which is rare.
                _drops = drain_abbrev_drops()
                if _drops:
                    with open(drops_path, "a", encoding="utf-8") as dfh:
                        for d in _drops:
                            dfh.write(json.dumps(d, ensure_ascii=False) + "\n")
                # Same contract for the adjacent-head-noun guard. A separate sidecar,
                # because mixing two gates' negative space in one file makes each one's rate
                # unrecoverable — and the rate is the only thing that says whether the gate is
                # recall-safe. Draining it here is also the WIRING TEST: a gate that drops nothing
                # and a gate that is never called are indistinguishable without this file.
                _head_drops = drain_head_drops()
                if _head_drops:
                    with open(head_drops_path, "a", encoding="utf-8") as dfh:
                        for d in _head_drops:
                            dfh.write(json.dumps(d, ensure_ascii=False) + "\n")
                processed.add(pmid)
                appended += len(pairs)
                consecutive_errors = 0
                if limit_papers and len(processed) >= limit_papers:
                    break  # dry-run slice: stop after N papers
            except Exception as exc:            # noqa: BLE001 — one paper must not kill the run
                consecutive_errors += 1
                sys.stderr.write(f"WARNING: Stage A paper {pmid} failed ({type(exc).__name__}); skipped.\n")
                if consecutive_errors >= max_consecutive_errors:
                    _write_state(state_path, processed, {"aborted_at_index": idx})
                    raise RuntimeError(f"aborting: {consecutive_errors} consecutive paper failures")
                continue
            done_since_ckpt += 1
            if done_since_ckpt >= checkpoint_every:
                _write_state(state_path, processed, {"appended_total_pairs": appended})
                rate = (idx + 1) / max(1e-9, time.time() - t0)
                print(f"[stage-a] {len(processed):,} papers done, {appended:,} pairs, {rate:.0f} papers/s",
                      flush=True)
                done_since_ckpt = 0

    _write_state(state_path, processed, {"appended_total_pairs": appended})
    if domain_verdict is not None:
        print(f"[stage-a] domain gate skipped {off_domain_skipped:,} off-domain papers", flush=True)
    return appended


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--corpus", default=None, help="corpus jsonl (required unless --finalize-only).")
    # 2026-07-05: default is v10 = mirror_v4 ∪ grounded hero/PoC lexicon, reject_ambiguous_abbrev ON,
    # + the 21-surface protein-role homograph hygiene (basic/fused/twist/…; grounding_specificity.
    # _PROTEIN_ROLE_HOMOGRAPH_SURFACES). Adds the Enzyme(EC)/Transporter(UniProt) NER lanes that v5-v9
    # lacked (they reverted to mirror_v3), while keeping the v7-v9 abbrev-rejection hardening. Rebuild:
    # `python scripts/build_ner_dictionary.py --db artifacts/grounding/mirror_v4.sqlite \
    #  --out artifacts/grounding/ner_automaton_v10.pkl --min-len 3`. (f8_measure stays on v3 — frozen benchmark.)
    ap.add_argument("--automaton", default=CANONICAL_AUTOMATON)
    ap.add_argument("--out", default="artifacts/stage_a/pairs.jsonl")
    ap.add_argument("--checkpoint-every", type=int, default=HP.Grounding.STAGE_A_CHECKPOINT_EVERY)
    ap.add_argument("--full-text-dir", default=None,
                    help="dir of <pmcid>.txt full-text files (used when a paper lacks full_text_path).")
    ap.add_argument("--gliner", action="store_true",
                    help="A2: also run GLiNER on the gaps (dict-priority). Default off — A1 dict alone "
                         "out-recalls GLiNER (later-28). NOT yet wired; A1-only for V1.")
    # Inert today (A1 dict spans already carry their CURIE from the automaton; only the A2/--gliner
    # path would re-ground, and it is not wired). Default tracks the canonical mirror for when it lands.
    ap.add_argument("--mirror-db", default=CANONICAL_MIRROR)
    # T3 (domino C-2a): default OFF (legacy = every candidate sentence extracted). When set, an
    # ATTRIBUTED restatement ("previously found only in ... [31]") is diverted to audit-only BEFORE
    # the paid Stage-B RE/RAG spend. Also readable via env EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER=1.
    ap.add_argument("--attribution-prefilter", action="store_true",
                    help="divert SECONDARY (attributed-restatement) sentences to audit-only at "
                         "extraction time (default off = legacy; env EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER).")
    # $0 deterministic domain gate: drop off-domain papers (recombinant/environmental/plant/food/
    # engineered) before extraction. Default OFF (reversible); env EVIDENCE_GRAPH_DOMAIN_GATE=1 also enables.
    # Audited 2026-07-04h: catches ~8-14% at 0 false-positive; residual off-domain (~2/3) needs richer
    ap.add_argument("--domain-gate", action="store_true",
                    help="drop off-domain papers via paper_domain_verdict before extraction "
                         "(default off; env EVIDENCE_GRAPH_DOMAIN_GATE).")
    ap.add_argument("--domain-classifier", default=None,
                    help='"module:attr" -> a DomainClassifier (the local TITAN X encoder) for the domain '
                         "local tier; judges only the residual the $0 cues keep. Requires --domain-gate.")
    # Corpus is always STREAMED (O(1) RAM). Optional sharding for parallel full-runs on a RAM-bound
    # host: run M workers each with --shard-count M --shard-index i (0..M-1) and a distinct --out, then
    # concatenate. Disjoint line indices ⇒ disjoint PMIDs ⇒ no dedup needed.
    ap.add_argument("--shard-count", type=int, default=1, help="total shards for a parallel run (default 1 = whole corpus).")
    ap.add_argument("--shard-index", type=int, default=0, help="0-based shard this worker processes (0 <= i < shard-count).")
    ap.add_argument("--limit-papers", type=int, default=0, help="dry-run: stop after N papers (0 = whole corpus).")
    # --- final contextual grounding-validation pre-filter --------------------------
    ap.add_argument("--filtered-out", default=None,
                    help="cleaned output after grounding validation (default: <out-dir>/pairs_v3_fully_filtered.jsonl).")
    ap.add_argument("--skip-validation", action="store_true",
                    help="bypass the PAID grounding-validator LLM pre-filter (also: env EVIDENCE_GRAPH_SKIP_GROUNDING_VALIDATION). "
                         "The $0 spec gate (null-CURIE + specificity) STILL runs unless --no-spec-gate.")
    ap.add_argument("--no-spec-gate", action="store_true",
                    help="in --skip-validation mode, ALSO skip the $0 spec gate, emitting the fully raw --out. "
                         "Default: the free spec gate runs even when the paid validator is skipped.")
    ap.add_argument("--class-gate", action="store_true",
                    help="in --skip-validation mode, ALSO run the $0 class gate (rules C/M/O/Q, P excluded) — the "
                         "free precision rules unbundled from the paid validator (also: env EVIDENCE_GRAPH_CLASS_GATE).")
    ap.add_argument("--max-validate", type=int, default=HP.Grounding.MAX_VALIDATE,
                    help="loss-averse cap: abort if more than N groundings would be paid-validated (raise for scale).")
    ap.add_argument("--validate-workers", type=int, default=HP.Grounding.VALIDATE_WORKERS, help="concurrent validator requests.")
    ap.add_argument("--finalize-only", default=None,
                    help="skip extraction; run the validation pre-filter on this existing raw pairs file "
                         "(e.g. a harvested shard slice). Writes --filtered-out.")
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--api-key-env", default="BEDROCK_API_KEY",
                    help="env var holding the validator API key (Bedrock gateway; Gemini retired 2026-07-18).")
    ap.add_argument("--validator-model", default=None,
                    help="validator Bedrock model id (default gpt-oss-120b; qwen3-32b also fine — no proposer!=verifier constraint).")
    ap.add_argument("--validator-base-url", default=None,
                    help="validator OpenAI-compat base URL (default: the BEDROCK_BASE_URL env var).")
    args = ap.parse_args(argv)

    def _filtered_path() -> str:
        if args.filtered_out:
            return args.filtered_out
        base = args.finalize_only or args.out
        return str(Path(base).parent / "pairs_v3_fully_filtered.jsonl")

    skip = bool(args.skip_validation) or bool(os.environ.get("EVIDENCE_GRAPH_SKIP_GROUNDING_VALIDATION"))
    class_gate = bool(args.class_gate) or bool(os.environ.get("EVIDENCE_GRAPH_CLASS_GATE"))

    # finalize-only: run the validator pre-filter on an existing raw pairs file (no extraction).
    if args.finalize_only:
        if skip:
            # $0 spec-only cleanup of an already-extracted raw pool (no API, no re-extraction).
            funnel = finalize_spec_only(args.finalize_only, _filtered_path(),
                                        apply_spec_gate=not args.no_spec_gate,
                                        apply_class_gate=class_gate)
            print(json.dumps(funnel, indent=1, ensure_ascii=False))
            return 0
        api_key = _load_env_key(args.env_file, args.api_key_env)
        if not api_key:
            raise SystemExit(f"{args.api_key_env} not set (checked {args.env_file} + shell).")
        funnel = finalize_with_validation(args.finalize_only, _filtered_path(), api_key=api_key,
                                          max_workers=args.validate_workers, max_validate=args.max_validate,
                                          model=args.validator_model, api_base_url=args.validator_base_url)
        print(json.dumps(funnel, indent=1, ensure_ascii=False))
        return 0

    if not args.corpus:
        raise SystemExit("--corpus is required (unless --finalize-only).")

    gliner = None
    if args.gliner:
        raise SystemExit("--gliner (A2) is not yet wired; run A1-only for V1 "
                         "(dict already out-recalls GLiNER — see the project documentation).")

    t0 = time.time()
    # None (flag absent) lets env EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER decide; True forces it on.
    prefilter = True if args.attribution_prefilter else None
    domain_gate = bool(args.domain_gate) or bool(os.environ.get("EVIDENCE_GRAPH_DOMAIN_GATE"))

    # ── RUN MANIFEST — see the same block in run_stage_a_forkpool.py for the why.
    # Written here, AFTER the flags are resolved and BEFORE extraction starts, so it records the
    # values the run actually uses rather than the ones config.py declares. `--finalize-only`
    # returns above and is deliberately NOT manifested: it re-filters an existing pool rather than
    # producing one, so its provenance is the manifest of the run that built its input.
    manifest = emit_manifest(
        "stage_a",
        artifacts={"corpus": args.corpus, "automaton": args.automaton,
                   "mirror": args.mirror_db, "out": args.out},
        cli_overrides={"EVIDENCE_GRAPH_DOMAIN_GATE": domain_gate,
                       "EVIDENCE_GRAPH_SKIP_GROUNDING_VALIDATION": skip,
                       "EVIDENCE_GRAPH_CLASS_GATE": class_gate},
        notes={"entry_point": "run_stage_a_pairs",
               "attribution_prefilter": prefilter, "shard_count": args.shard_count,
               "shard_index": args.shard_index, "limit_papers": args.limit_papers,
               "spec_gate": not args.no_spec_gate},
    )
    os.environ["EVIDENCE_GRAPH_RUN_MANIFEST_ID"] = manifest.run_id
    print(f"[manifest] {manifest.path()}  run_id={manifest.run_id}", flush=True)
    drift = manifest.config_drift({"automaton": CANONICAL_AUTOMATON, "mirror": CANONICAL_MIRROR})
    # FLAG drift too — config_drift only ever compared artifact PATHS, so a run whose scope or
    # gate flags differed from the registry passed silently. See run_manifest.flag_drift.
    fdrift = manifest.flag_drift()
    if fdrift:
        print(f"[manifest]  FLAG DRIFT vs the registry defaults:", flush=True)
        for d in fdrift:
            print(f"[manifest]   {d['severity']}: {d['flag']} = {d['resolved']!r} "
                  f"(registry default {d['declared_default']!r}, source {d['source']})", flush=True)
    if drift:
        print(f"[manifest]  CONFIG DRIFT vs src/config.py: {drift}", flush=True)
    domain_classifier = None
    if args.domain_classifier:
        import importlib
        mod, _, attr = args.domain_classifier.partition(":")
        obj = getattr(importlib.import_module(mod), attr)
        domain_classifier = obj() if callable(obj) and not hasattr(obj, "classify") else obj
        domain_gate = True  # a classifier implies the gate
    n = run_stage_a(corpus=args.corpus, automaton_path=args.automaton, out=args.out,
                    checkpoint_every=args.checkpoint_every, full_text_dir=args.full_text_dir,
                    gliner=gliner, attribution_prefilter=prefilter,
                    shard_index=args.shard_index, shard_count=args.shard_count,
                    limit_papers=args.limit_papers, domain_gate=domain_gate,
                    domain_classifier=domain_classifier)
    print(f"Stage A done: {n:,} pairs -> {args.out}  ({time.time() - t0:.0f}s)")

    if skip:
        if args.no_spec_gate:
            print("[validation] skipped; raw --out only (--no-spec-gate: even the $0 spec gate off).")
            return 0
        funnel = finalize_spec_only(args.out, _filtered_path(), apply_class_gate=class_gate)
        print("[validation] paid LLM validator skipped; $0 spec gate applied (null-CURIE + specificity):")
        print(json.dumps(funnel, indent=1, ensure_ascii=False))
        return 0
    api_key = _load_env_key(args.env_file, args.api_key_env)
    if not api_key:
        print(f"[validation] SKIPPED — {args.api_key_env} not set; raw --out only. "
              f"(set the key or --skip-validation to silence.)", file=sys.stderr)
        return 0
    funnel = finalize_with_validation(args.out, _filtered_path(), api_key=api_key,
                                      max_workers=args.validate_workers, max_validate=args.max_validate,
                                      model=args.validator_model, api_base_url=args.validator_base_url)
    print(json.dumps(funnel, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
