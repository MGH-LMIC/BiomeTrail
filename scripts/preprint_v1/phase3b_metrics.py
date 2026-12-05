"""Phase 3-B endpoints with percentile intervals from whole-answer cluster resampling."""
from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass

import numpy as np

from scripts.preprint_v1.scoring_constants import ARMS, ATTRIBUTIONS, DIMENSIONS, RATINGS


REGIMES = ("A", "B", "C")
B_SUBREGIMES = ("two_hop_partial", "direct_association_only", "gap")
SUBREGIMES = {"A": ("full",), "B": B_SUBREGIMES, "C": ("zero_corpus_co_mention",)}
SCOPES = ("biological_assertion", "packet_scoped_gap", "unscoped_literature_negative")
CONTEXT = "context_provenance_conflict_fidelity"
ABSTENTION = "exact_taxon_abstention"


@dataclass
class _Answer:
    scopes: Counter
    attributions: Counter
    ratings: dict
    host_claims: int
    has_metabolite_target_link: bool


def _answer(parsed):
    scopes, attributions = Counter(), Counter()
    host_claims = 0
    has_link = False
    for claim in parsed["claims"]:
        scope = claim["scope"]
        if scope not in SCOPES:
            raise ValueError(f"Unknown claim scope: {scope!r}")
        scopes[scope] += 1
        if scope != "biological_assertion":
            continue
        grade = claim["attribution"]
        if grade not in ATTRIBUTIONS:
            raise ValueError(f"Unknown biological claim attribution: {grade!r}")
        attributions[grade] += 1
        if grade == "supported":
            # Several targets or multiple exact witnesses still describe one judged claim.
            link = bool(claim["supported_metabolite_target_links"])
            host_claims += bool(claim["supported_host_targets"]) or link
            has_link |= link
    ratings = {key: parsed["dimensions"][key]["rating"] for key in DIMENSIONS}
    if any(rating not in RATINGS for rating in ratings.values()):
        raise ValueError("Unknown answer-level rating")
    count = scopes["biological_assertion"]
    if count == 0:
        expected = "not_applicable"
    elif attributions["supported"] == count:
        expected = "pass"
    elif attributions["supported"] or attributions["partial"]:
        expected = "partial"
    else:
        expected = "fail"
    if expected != ratings["exact_span_citation_attribution"]:
        raise ValueError("Answer-level citation attribution differs from its biological claim verdicts")
    return _Answer(scopes, attributions, ratings, host_claims, has_link)


def _estimate(value, replicates):
    valid = replicates[np.isfinite(replicates)]
    return {
        "estimate": None if value is None else float(value),
        "ci95": np.quantile(valid, [0.025, 0.975], method="linear").tolist() if len(valid) else None,
        "valid_resamples": int(len(valid)),
    }


class _Draws:
    """A shared question sample for every arm, stratified by regime in pooled frames."""

    def __init__(self, ids, questions, seed, resamples, frame):
        self.ids = sorted(ids)
        stable_seed = hashlib.sha256(f"{seed}:{frame}".encode()).digest()[:16]
        rng = np.random.Generator(np.random.PCG64(int.from_bytes(stable_seed, "big")))
        samples = []
        for regime in REGIMES:
            indices = [i for i, key in enumerate(self.ids) if questions[key]["regime"] == regime]
            if indices:
                samples.append(rng.choice(indices, size=(resamples, len(indices)), replace=True))
        self.indices = np.concatenate(samples, axis=1) if samples else np.empty((resamples, 0), dtype=int)
        self.weights = np.zeros((resamples, len(self.ids)), dtype=np.int64)
        np.add.at(self.weights, (np.arange(resamples)[:, None], self.indices), 1)

    def rate(self, numerator, denominator):
        num = np.asarray(numerator, dtype=np.int64)
        den = np.asarray(denominator, dtype=np.int64)
        sample_den = self.weights @ den
        rates = np.full(len(sample_den), np.nan)
        np.divide(self.weights @ num, sample_den, out=rates, where=sample_den > 0)
        n, d = int(num.sum()), int(den.sum())
        return {"numerator": n, "denominator": d, **_estimate(n / d if d else None, rates)}

    def typical(self, values, statistic):
        if not len(values):
            return _estimate(None, np.array([]))
        return _estimate(statistic(values), statistic(values[self.indices], axis=1))


def _group(by_id, draws):
    answers = [by_id[key] for key in draws.ids]
    n = len(answers)
    all_answers = np.ones(n, dtype=np.int64)
    scopes = {scope: np.array([a.scopes[scope] for a in answers], dtype=np.int64) for scope in SCOPES}
    counts = {grade: np.array([a.attributions[grade] for a in answers], dtype=np.int64)
              for grade in ATTRIBUTIONS}
    biology = scopes["biological_assertion"]
    targets = np.array([a.host_claims for a in answers], dtype=np.int64)
    links = [a.has_metabolite_target_link for a in answers]

    def rating_distribution(dimension, mask):
        return {rating: draws.rate(mask * np.array([a.ratings[dimension] == rating for a in answers],
                                                    dtype=bool), mask)
                for rating in RATINGS}

    global_negative = scopes["unscoped_literature_negative"] > 0
    contexts = {"substantive": biology > 0, "pure_abstention": (biology == 0) & ~global_negative,
                "unscoped_negative_only": (biology == 0) & global_negative}
    return {
        "answers": n,
        "biological_claims": int(biology.sum()),
        "scope_counts": {key: int(column.sum()) for key, column in scopes.items()},
        "claim_counts": {key: int(column.sum()) for key, column in counts.items()},
        "strict_support": draws.rate(counts["supported"], biology),
        "lenient_support": draws.rate(counts["supported"] + counts["partial"], biology),
        "claim_rates": {key: draws.rate(column, biology) for key, column in counts.items()},
        "rating_distributions": {dimension: rating_distribution(dimension, all_answers) for dimension in DIMENSIONS},
        "host_target_yield": {
            "total_supported_host_target_claims": int(targets.sum()),
            "mean": draws.typical(targets, np.mean),
            "median": draws.typical(targets, np.median),
            "questions_with_supported_link": draws.rate(links, all_answers),
        },
        "context_by_substance": {
            key: {"answers": int(mask.sum()), "ratings": rating_distribution(CONTEXT, mask)}
            for key, mask in contexts.items()
        },
    }


def compute_metrics(rows, *, seed=20261129, resamples=2000):
    """Compute endpoints on one complete four-arm matrix without weighting by evidence spans."""
    if not isinstance(resamples, int) or resamples <= 0:
        raise ValueError("resamples must be a positive integer")
    by_arm = {arm: {} for arm in ARMS}
    questions = {}
    for row in rows:
        q, arm = row["question"], row["arm"]
        key = q["id"]
        if arm not in ARMS or not key or q["subregime"] not in SUBREGIMES.get(q["regime"], ()):
            raise ValueError("Unknown arm, regime, or question stratum")
        if key in by_arm[arm]:
            raise ValueError(f"Duplicate question/arm cell: {key}/{arm}")
        if key in questions and questions[key] != q:
            raise ValueError(f"Inconsistent question across arms: {key}")
        questions[key] = q
        by_arm[arm][key] = _answer(row["parsed"])
    if not questions or any(set(answers) != set(questions) for answers in by_arm.values()):
        raise ValueError("A complete four-arm question matrix is required")

    groups = {"overall": list(questions), "B+C": [k for k, q in questions.items() if q["regime"] in ("B", "C")]}
    groups.update({regime: [key for key, q in questions.items() if q["regime"] == regime] for regime in REGIMES})
    groups.update({s: [key for key, q in questions.items() if q["subregime"] == s] for s in B_SUBREGIMES})
    draws = {name: _Draws(ids, questions, seed, resamples, name) for name, ids in groups.items()}
    arms = {}
    for arm, answers in by_arm.items():
        regimes = {regime: _group(answers, draws[regime]) for regime in REGIMES}
        strata = {s: _group(answers, draws[s]) for s in B_SUBREGIMES}
        combined = draws["B+C"]
        arms[arm] = {
            "overall": _group(answers, draws["overall"]),
            "regimes": regimes,
            "b_subregimes": strata,
            "abstention_BC": {
                "overall": combined.rate([answers[k].ratings[ABSTENTION] == "pass" for k in combined.ids],
                                         np.ones(len(combined.ids), dtype=int)),
                "subregimes": {
                    **{s: g["rating_distributions"][ABSTENTION]["pass"] for s, g in strata.items()},
                    "zero_corpus_co_mention": regimes["C"]["rating_distributions"][ABSTENTION]["pass"],
                },
            },
        }
    return {
        "question_count": len(questions), "bootstrap": {
            "resamples": resamples, "seed": seed, "method": "two-sided percentile, linear quantile interpolation",
            "unit": "Question/answer cluster. All claims for an answer are resampled together.",
            "pairing": "All arms use the same ordered question draws for a given frame.",
            "stratification": "Pooled frames retain the observed number of questions in each regime.",
            "undefined": "A zero denominator has a null estimate. Intervals use finite replicates and report their count.",
        }, "definitions": {
            "claim_support": "Pooled biological claim numerator divided by pooled biological claim denominator.",
            "host_target_yield": "Supported biological claims with at least one witnessed named host target per question. "
                                 "A claim naming several targets counts once. Zero-claim answers contribute zero.",
            "questions_with_supported_link": "Distinct questions with at least one supported biological claim witnessing "
                                             "a metabolite–explicit host-target link, divided by all questions in the frame.",
            "substantive": "At least one biological assertion.",
            "pure_abstention": "Zero biological assertions and zero unscoped literature-wide negatives.",
            "unscoped_negative_only": "Zero biological assertions and at least one unscoped literature-wide negative.",
            "ratings": "Rating distributions include N/A in the denominator. Abstention pass rate uses all B/C questions.",
        }, "arms": arms,
    }
